"""Generate CI-only auth identity shim and fixture map; never run on a real stack."""
import json
from pathlib import Path
import sys
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dataset

out = Path(sys.argv[1])
out.mkdir(exist_ok=False)
manifest = dataset.generate(out / "fixture")
mapping = {}
with (out / "shim.sql").open("x") as f:
    f.write("""CREATE ROLE anon NOLOGIN;
CREATE ROLE authenticated NOLOGIN;
CREATE SCHEMA auth;
CREATE TABLE auth.users (id uuid PRIMARY KEY, email text NOT NULL UNIQUE);
CREATE FUNCTION auth.uid() RETURNS uuid LANGUAGE sql STABLE AS $$
 SELECT nullif(current_setting('request.jwt.claim.sub', true), '')::uuid
$$;
GRANT USAGE ON SCHEMA auth TO anon, authenticated;
GRANT EXECUTE ON FUNCTION auth.uid() TO anon, authenticated;
""")
    for i, r in enumerate(dataset.rows("users", manifest["post_count"], manifest["seed"])):
        native = str(uuid.UUID(int=i+1))
        mapping[r["id"]] = native
        f.write(f"INSERT INTO auth.users VALUES ('{native}', '{r['email']}');\n")
(out / "map.json").write_text(json.dumps(mapping))
