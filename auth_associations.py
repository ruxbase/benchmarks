"""Persisted authentication associations for the Ruxbase schema.

Ruxbase keeps users in the auth collection bench_users, which carries the tenant_id and
email columns the fixture defines. Every canonical user must authenticate with the credential
the seed generated, and the returned record must carry the same id, email and tenant. A
wrong password must be refused for a sampled user, so the check cannot pass by accepting
anything. Messages never contain a password.
"""

COLLECTION = "bench_users"
NEGATIVE_SAMPLE_INDEX = 0


def need(ok, msg):
    if not ok:
        raise ValueError(msg)


def _wrong(password):
    return password[::-1] + "x" if password else "x"


def verify(users, credentials, authenticate):
    """users: canonical user rows. credentials: {id: {email, password}}.
    authenticate(email, password) -> record dict on success, None when refused."""
    need(users, "no canonical users to associate")
    matched = 0
    for index, row in enumerate(users):
        cred = credentials.get(row["id"])
        need(isinstance(cred, dict) and cred.get("email") == row["email"], "credential missing for canonical user")
        record = authenticate(cred["email"], cred["password"])
        need(isinstance(record, dict), "canonical user could not authenticate")
        need(record.get("id") == row["id"], "authenticated record id differs from canonical user")
        need(record.get("email") == row["email"], "authenticated record email differs from canonical user")
        need(record.get("tenant_id") == row["tenant_id"], "authenticated record tenant differs from canonical user")
        need(record.get("collectionName", COLLECTION) == COLLECTION, "authenticated record is in the wrong collection")
        matched += 1
        if index == NEGATIVE_SAMPLE_INDEX:
            refused = authenticate(cred["email"], _wrong(cred["password"])) is None
            need(refused, "wrong password was accepted; association is not verified")
    return {"collection": COLLECTION, "checked": len(users), "matched": matched,
            "wrong_password_refused": True}
