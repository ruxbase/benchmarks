import unittest

import auth_associations as aa

USERS = [{"id": f"u{i:04d}", "email": f"bench{i:03d}@example.invalid", "tenant_id": f"t{i % 3}"} for i in range(4)]


def credentials():
    return {u["id"]: {"email": u["email"], "password": "pw-" + u["id"]} for u in USERS}


def honest(email, password):
    user = next(u for u in USERS if u["email"] == email)
    if password != "pw-" + user["id"]:
        return None
    return dict(user, collectionName="bench_users")


class AuthAssociationTests(unittest.TestCase):
    def test_positive_every_user_matches_with_wrong_password_refused(self):
        result = aa.verify(USERS, credentials(), honest)
        self.assertEqual(result["checked"], 4)
        self.assertEqual(result["matched"], 4)
        self.assertTrue(result["wrong_password_refused"])

    def test_refuses_accepting_any_password(self):
        def permissive(email, password):
            return next(dict(u, collectionName="bench_users") for u in USERS if u["email"] == email)
        with self.assertRaises(ValueError):
            aa.verify(USERS, credentials(), permissive)

    def test_refuses_record_that_differs_in_id_email_tenant_or_collection(self):
        for field, value in (("id", "other"), ("email", "x@example.invalid"), ("tenant_id", "t9"),
                             ("collectionName", "users")):
            with self.subTest(field=field):
                def wrong(email, password, field=field, value=value):
                    record = honest(email, password)
                    if record is None:
                        return None
                    return dict(record, **{field: value})
                with self.assertRaises(ValueError):
                    aa.verify(USERS, credentials(), wrong)

    def test_refuses_missing_credential_or_unauthenticated_user(self):
        creds = credentials()
        del creds["u0002"]
        with self.assertRaises(ValueError):
            aa.verify(USERS, creds, honest)
        with self.assertRaises(ValueError):
            aa.verify(USERS, credentials(), lambda e, p: None)

    def test_error_messages_never_contain_passwords(self):
        creds = credentials()
        with self.assertRaises(ValueError) as ctx:
            aa.verify(USERS, creds, lambda e, p: None)
        for cred in creds.values():
            self.assertNotIn(cred["password"], str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
