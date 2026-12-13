# Appwrite native owner-update contract evidence

The pinned 2.8.0 TablesDB Rows/Update.php accepts both partial row data and permissions. The official row permission model does not by itself establish immutable ownership, tenant and reference fields. Do not grant ordinary UPDATE on canonical benchmark rows until an equivalent server-enforced policy is demonstrated.

The official hosted CI diagnostic creates one additional isolated synthetic table (bench_write_contract), with empty table-level permissions and one owner-update row. The canonical five benchmark tables are unchanged. It verifies legitimate content update/restoration and nonowner denials; independently reads state after attempts to change three synthetic references or remove a synthetic peer read permission. Each attempt is restored and verified using the scoped setup key outside measurement. Only ordinary JWTs are used for the attempted changes. No public grants or real data are used. The synthetic table disappears with the disposable CI stack. The procedure refuses other environments.

Outcomes: MUTABLE if the exact proposed state is persisted, REJECTED_UNCHANGED if the request is rejected and original state independently verified. Anything ambiguous fails the diagnostic. Any mutable protected field or ACL means NOT_EQUIVALENT; all four denials still require review. A successful diagnostic means evidence collection succeeded, not that native mixed is safe. No ranked performance claim, no engine modifications, no native mixed support enabled. The next decision is either a reviewed equivalent server-enforced contract or explicitly excluding non-equivalent write workloads from shared native comparisons (a separately labelled mediated route is not directly comparable).

Source: Appwrite commit 24e14b4b584fcd0c765b469f4d6b605fe260b316, src/Appwrite/Platform/Modules/Databases/Http/TablesDB/Tables/Rows/Update.php and .../Databases/Collections/Documents/Update.php; https://appwrite.io/docs/products/databases/tablesdb/permissions.

Candidate live result pending.
