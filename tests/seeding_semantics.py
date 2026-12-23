"""What an application sees on seeded data: filter, sort, token refresh, mixed use, realtime.

Every answer is checked against the fixture definition and returned, so that runs on data seeded
in different ways can also be compared with each other. It leaves the dataset as it found it.
"""
import http.client
import json
from urllib.parse import urlencode

import dataset
import seed_ruxbase

PAGE = 20
EVENT_SECONDS = 20
SILENCE_SECONDS = 3
POSTS_PATH = seed_ruxbase.path_for("posts")
USERS_PATH = "/api/collections/bench_users"
TOPIC = "bench_posts/*"
FIELDS = ("id", "tenant_id", "author_id", "category_id", "title", "body", "n", "published")


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


class Events:
    """One realtime connection, subscribed to the posts collection."""

    def __init__(self, port: int, token: str) -> None:
        self.connection = http.client.HTTPConnection("127.0.0.1", port, timeout=EVENT_SECONDS)
        self.connection.request("GET", "/api/realtime", headers={"Accept": "text/event-stream",
                                                                "Authorization": token})
        self.stream = self.connection.getresponse()
        client_id = self.next()[1]["clientId"]
        status, _ = seed_ruxbase.Client(port, EVENT_SECONDS).request(
            "POST", "/api/realtime", token, {"clientId": client_id, "subscriptions": [TOPIC]})
        check(status == 204, f"subscription refused with HTTP {status}")

    def next(self) -> tuple[str, dict]:
        name, data = "", ""
        while True:
            line = self.stream.readline().decode()
            check(line != "", "the realtime stream ended")
            line = line.rstrip("\r\n")
            if line.startswith("event:"):
                name = line[6:].strip()
            elif line.startswith("data:"):
                data += line[5:].strip()
            elif not line and data:
                return name, json.loads(data)

    def silent(self) -> bool:
        self.connection.sock.settimeout(SILENCE_SECONDS)
        try:
            self.next()
        except TimeoutError:
            return True
        return False

    def close(self) -> None:
        self.connection.close()


def _rows(items: list[dict]) -> list[list]:
    return [[item[name] for name in FIELDS] for item in items]


def _listing(client, token: str, expected: list[dict], **query) -> list[list]:
    found = seed_ruxbase.ok(client, "GET", f"{POSTS_PATH}?{urlencode(query)}", token)
    start = (query.get("page", 1) - 1) * PAGE
    check(found["totalItems"] == len(expected), f"wrong total for {query}")
    check(_rows(found["items"]) == _rows(expected[start:start + PAGE]), f"wrong rows for {query}")
    return _rows(found["items"])


def _login(client, user: dict) -> str:
    return seed_ruxbase.auth(client, "bench_users", user["email"], user["password"])


def queries(client, token: str, own: list[dict]) -> dict:
    author, category = own[0]["author_id"], own[0]["category_id"]
    by_n = sorted(own, key=lambda r: (r["n"], r["id"]))
    cases = {
        "filter_range": ([r for r in by_n if r["n"] >= 500000 and r["published"]],
                         {"filter": "n >= 500000 && published = true", "sort": "n,id"}),
        "filter_relation": ([r for r in own if r["author_id"] == author
                             and r["category_id"] == category],
                            {"filter": f'author_id = "{author}" && category_id = "{category}"',
                             "sort": "id"}),
        "filter_text": ([r for r in own if "ab" in r["title"]],
                        {"filter": 'title ~ "ab"', "sort": "id"}),
        "sort_descending": (sorted(own, key=lambda r: (-r["n"], r["id"])), {"sort": "-n,id"}),
        "sort_title": (sorted(own, key=lambda r: r["title"]), {"sort": "title"}),
        "sort_second_page": (by_n, {"sort": "n,id", "page": 2}),
    }
    return {name: _listing(client, token, expected, perPage=PAGE, **query)
            for name, (expected, query) in cases.items()}


def token_refresh(client, users: list[dict], own: list[dict]) -> dict:
    token = _login(client, users[0])
    refreshed = seed_ruxbase.ok(client, "POST", f"{USERS_PATH}/auth-refresh", token)
    check(refreshed["record"]["email"] == users[0]["email"], "refresh returned another user")
    _listing(client, refreshed["token"], sorted(own, key=lambda r: r["id"]), perPage=PAGE, sort="id")
    seed_ruxbase.denied(client, "POST", f"{USERS_PATH}/auth-refresh", "not-a-token")
    seed_ruxbase.denied(client, "POST", f"{USERS_PATH}/auth-refresh")
    return {"refreshed": True, "record": refreshed["record"]["id"]}


def mixed(client, admin: str, owner: str, other: str, own: list[dict]) -> dict:
    """Reads and writes interleaved, each write read back, then undone."""
    created = {**own[0], "id": "p" + "d" * 14, "title": "mixed"}
    outcomes = []
    for index, row in enumerate(own[:5]):
        path = f"{POSTS_PATH}/{row['id']}"
        check(_rows([seed_ruxbase.ok(client, "GET", path, owner)]) == _rows([row]), "read differs")
        if row["author_id"] == own[0]["author_id"]:
            title = f"patched {index}"
            seed_ruxbase.ok(client, "PATCH", path, owner, {"title": title})
            check(seed_ruxbase.ok(client, "GET", path, owner)["title"] == title, "patch was lost")
            seed_ruxbase.ok(client, "PATCH", path, owner, {"title": row["title"]})
            outcomes.append("patched")
        else:
            seed_ruxbase.denied(client, "PATCH", path, owner, {"title": "not mine"})
            outcomes.append("refused")
        seed_ruxbase.denied(client, "GET", path, other)
        seed_ruxbase.ok(client, "POST", POSTS_PATH, admin, created)
        seed_ruxbase.ok(client, "GET", f"{POSTS_PATH}/{created['id']}", owner)
        status, _ = client.request("DELETE", f"{POSTS_PATH}/{created['id']}", admin)
        check(status == 204, "delete failed")
        seed_ruxbase.denied(client, "GET", f"{POSTS_PATH}/{created['id']}", admin)
    check({"patched", "refused"} <= set(outcomes), "both write outcomes are needed")
    return {"outcomes": outcomes}


def join_tenants(stack, users: list[dict]) -> None:
    """A tenant user may only subscribe with an active membership of the engine's own tenant
    registry, which the benchmark fixtures do not use. Added to this disposable database only."""
    stack.psql("""
CREATE TABLE IF NOT EXISTS _tenants (id VARCHAR(15) PRIMARY KEY, name VARCHAR(255) NOT NULL,
  slug VARCHAR(255) NOT NULL UNIQUE, status VARCHAR(32) NOT NULL DEFAULT 'active',
  created TIMESTAMPTZ NOT NULL DEFAULT NOW(), updated TIMESTAMPTZ NOT NULL DEFAULT NOW());
CREATE TABLE IF NOT EXISTS _tenant_memberships (id VARCHAR(15) PRIMARY KEY,
  tenant_id VARCHAR(15) NOT NULL REFERENCES _tenants(id) ON DELETE CASCADE,
  user_id VARCHAR(15) NOT NULL, role VARCHAR(64) NOT NULL DEFAULT 'member',
  status VARCHAR(32) NOT NULL DEFAULT 'active', created TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated TIMESTAMPTZ NOT NULL DEFAULT NOW(), CONSTRAINT uq_tenant_user UNIQUE (tenant_id, user_id));
""")
    for index, user in zip((0, 2), users):
        tenant = dataset.record_id("t", index // 2)
        stack.psql(f"INSERT INTO _tenants (id, name, slug) VALUES ('{tenant}', '{tenant}', '{tenant}') "
                   "ON CONFLICT DO NOTHING;\n"
                   "INSERT INTO _tenant_memberships (id, tenant_id, user_id) SELECT "
                   f"'m{index:014x}', tenant_id, id FROM bench_users WHERE id = "
                   f"'{dataset.record_id('u', index)}' ON CONFLICT DO NOTHING;")


def realtime(client, port: int, admin: str, owner: str, other: str, own: list[dict]) -> dict:
    """The tenant sees its own post created, updated and deleted; another tenant sees nothing."""
    record = {**own[0], "id": "p" + "c" * 14, "title": "live"}
    path = f"{POSTS_PATH}/{record['id']}"
    subscriber, stranger = Events(port, owner), Events(port, other)
    try:
        seed_ruxbase.ok(client, "POST", POSTS_PATH, admin, record)
        seed_ruxbase.ok(client, "PATCH", path, owner, {"title": "changed"})
        status, _ = client.request("DELETE", path, admin)
        check(status == 204, "delete failed")
        events = [subscriber.next() for _ in range(3)]
        seen = [[topic, e["action"], e["record"]["id"], e["record"]["title"]] for topic, e in events]
        check([row[1:3] for row in seen] == [[action, record["id"]] for action in
                                             ("create", "update", "delete")], f"events: {seen}")
        check(subscriber.silent(), "a repeated or unexpected event was delivered")
        check(stranger.silent(), "another tenant received an event")
    finally:
        subscriber.close()
        stranger.close()
    return {"events": seen}


def _context(stack, seeded: dict, manifest: dict):
    port = stack.app_port()
    client = seed_ruxbase.Client(port, 600)
    admin = seed_ruxbase.auth(client, "_superusers", seeded["superuser"]["email"],
                              seeded["superuser"]["password"])
    users = [seeded["users"][dataset.record_id("u", index)] for index in (0, 2)]
    tenant = dataset.record_id("t", 0)
    own = sorted((r for r in seed_ruxbase.expected_rows("posts", manifest)
                  if r["tenant_id"] == tenant), key=lambda r: r["id"])
    return port, client, admin, users, own


def probe(stack, seeded: dict, manifest: dict) -> dict:
    """Against the running application."""
    port, client, admin, users, own = _context(stack, seeded, manifest)
    owner, other = (_login(client, user) for user in users)
    found = {"queries": queries(client, owner, own),
             "token_refresh": token_refresh(client, users, own),
             "mixed": mixed(client, admin, owner, other, own)}
    join_tenants(stack, users)
    return {**found, "realtime": realtime(client, port, admin, owner, other, own)}


def probe_strict(stack, seeded: dict, manifest: dict) -> dict:
    """Against an application started with strict row-level security."""
    port, client, admin, users, own = _context(stack, seeded, manifest)
    state = seed_ruxbase.ok(client, "GET", "/api/collections/bench_posts/rls", admin)
    check(state.get("strict") is True, "the server is not in strict RLS mode")
    check(state.get("applyStatus") == "applied", f"RLS policies not applied: {state.get('applyStatus')}")
    policies = stack.psql("SELECT count(*) FROM pg_policies WHERE tablename = 'bench_posts';").strip()
    check(int(policies) > 0, "no PostgreSQL policy protects bench_posts")
    owner, other = (_login(client, user) for user in users)
    anonymous = seed_ruxbase.ok(client, "GET", POSTS_PATH)
    check(anonymous["totalItems"] == 0, "rows are visible without a user")
    join_tenants(stack, users)
    return {"policies": [state["applyStatus"], int(policies)],
            "queries": queries(client, owner, own),
            "mixed": mixed(client, admin, owner, other, own),
            "realtime": realtime(client, port, admin, owner, other, own)}
