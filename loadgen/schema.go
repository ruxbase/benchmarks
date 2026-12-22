package main

import "net/http"

// The sh_* collections hold everything that needs other rules or writes than the
// canonical bench_* collections allow.
const (
	metaCollection          = "sh_meta"
	createdPosts            = "sh_posts"
	deletesCollection       = "sh_deletes"
	parentsCollection       = "sh_parents"
	childrenCollection      = "sh_children"
	accountsCollection      = "sh_accounts"
	notesCollection         = "sh_notes"
	publicCollection        = "sh_public"
	authenticatedCollection = "sh_authenticated"
	ownedCollection         = "sh_owned"
	relatedCollection       = "sh_related"
	rlsCollection           = "sh_rls"
	subscribersCollection   = "sh_subscribers"
	eventsCollection        = "sh_events"
	jsItemsCollection       = "sh_js_items"
	goItemsCollection       = "sh_go_items"
	statsView               = "sh_post_stats"
)

const (
	authenticatedRule = `@request.auth.id != ""`
	ownerRule         = authenticatedRule + ` && owner_id = @request.auth.id`
	tenantRule        = authenticatedRule + ` && tenant_id = @request.auth.tenant_id`
	authorRule        = tenantRule + ` && author_id = @request.auth.id`
	relationRule      = authenticatedRule + ` && post_id.author_id = @request.auth.id`

	publicRows        = 10_000
	ruleRows          = 4_000 // 20 records for each user
	childrenPerParent = 4
	defaultCascade    = 6_000
	minDeletePool     = 20_000
	maxDeletePool     = 40_000
)

type metaRecord struct {
	Key   string `json:"key"`
	Value string `json:"value"`
}

// collectionDef describes a collection created by prepare. Relations name their
// target collection; prepare resolves its id.
type collectionDef struct {
	name        string
	kind        string // base (default), auth or view
	fields      []map[string]any
	list, view  *string
	create      *string
	update, del *string
	indexes     []string
	query       string
	rows        func(e *env) int
	row         func(e *env, k int) map[string]any
}

func rule(s string) *string { return &s }

func text(name string) map[string]any {
	return map[string]any{"name": name, "type": "text", "required": true}
}

func relation(name, target string) map[string]any {
	return map[string]any{"name": name, "type": "relation", "collectionId": target, "maxSelect": 1, "required": true}
}

func cascade(name, target string) map[string]any {
	field := relation(name, target)
	field["cascadeDelete"] = true
	return field
}

func owned(name string, extra ...map[string]any) collectionDef {
	r := rule(ownerRule)
	return collectionDef{name: name, list: r, view: r, create: r, update: r, del: r,
		fields:  append([]map[string]any{relation("owner_id", "bench_users"), text("title")}, extra...),
		indexes: []string{"CREATE INDEX idx_" + name + "_owner ON " + name + " (owner_id)"}}
}

func (d collectionDef) seeded(rows func(e *env) int) collectionDef {
	d.rows = rows
	d.row = func(e *env, k int) map[string]any { return itemBody(e.seededItem(d.name, k)) }
	return d
}

func (d collectionDef) withReadRule(r string) collectionDef {
	d.list, d.view = rule(r), rule(r)
	return d
}

func constant(n int) func(*env) int { return func(*env) int { return n } }

func deletePoolSize(e *env) int {
	return orDefault(e.spec.Options.DeletePool, min(max(e.fx.posts, minDeletePool), maxDeletePool))
}

func cascadePoolSize(e *env) int { return orDefault(e.spec.Options.CascadePool, defaultCascade) }

func postFields() []map[string]any {
	return []map[string]any{relation("tenant_id", "bench_tenants"), relation("author_id", "bench_users"),
		relation("category_id", "bench_categories"), text("title"), text("body"),
		{"name": "n", "type": "number", "onlyInt": true}, {"name": "published", "type": "bool"}}
}

// collectionDefs is in creation order: a relation target comes first.
func collectionDefs() []collectionDef {
	stamp := map[string]any{"name": "stamp", "type": "text"}
	children := owned(childrenCollection, cascade("parent_id", parentsCollection)).seeded(func(e *env) int { return cascadePoolSize(e) * childrenPerParent })
	children.indexes = append(children.indexes, "CREATE INDEX idx_sh_children_parent ON sh_children (parent_id)")
	children.row = func(e *env, k int) map[string]any {
		body := itemBody(e.seededItem(childrenCollection, k))
		body["owner_id"] = userID(k / childrenPerParent % userCount)
		body["parent_id"] = recordID(itemPrefix(parentsCollection), k/childrenPerParent)
		return body
	}
	related := collectionDef{name: relatedCollection, fields: []map[string]any{relation("post_id", postsCollection), text("title")}}.
		withReadRule(relationRule).seeded(func(e *env) int { return min(ruleRows, e.fx.posts) })
	events := owned(eventsCollection, text("run"), map[string]any{"name": "seq", "type": "number", "onlyInt": true}).withReadRule(authenticatedRule)

	return []collectionDef{
		{name: createdPosts, fields: postFields(), list: rule(tenantRule), view: rule(tenantRule),
			create: rule(authorRule), update: rule(authorRule), del: rule(authorRule),
			indexes: []string{"CREATE INDEX idx_sh_posts_tenant_n ON sh_posts (tenant_id, n)"}},
		owned(deletesCollection).seeded(deletePoolSize),
		owned(parentsCollection).seeded(cascadePoolSize),
		children,
		{name: accountsCollection, kind: "auth", fields: []map[string]any{text("username")}, create: rule(""),
			list: rule(authenticatedRule + " && id = @request.auth.id"), view: rule(authenticatedRule + " && id = @request.auth.id")},
		owned(notesCollection),
		owned(publicCollection).withReadRule("").seeded(constant(publicRows)),
		owned(authenticatedCollection).withReadRule(authenticatedRule).seeded(constant(ruleRows)),
		owned(ownedCollection).seeded(constant(ruleRows)),
		related,
		owned(rlsCollection).seeded(constant(ruleRows)),
		subscribersDef(),
		events,
		owned(jsItemsCollection, stamp),
		owned(goItemsCollection, stamp),
		{name: statsView, kind: "view", list: rule(tenantRule), view: rule(tenantRule),
			query: "SELECT category_id AS id, tenant_id, COUNT(id) AS total, SUM(n) AS sum_n FROM bench_posts GROUP BY category_id, tenant_id"},
	}
}

// subscribersDef mirrors the fixture users (same e-mail addresses and passwords)
// without a tenant_id field. The engine takes that field of the caller as its
// realtime tenant and refuses the subscription (HTTP 403) without a membership in
// its own tenant registry (realtimeSetSubscriptions in apis/realtime.go), which
// the canonical fixture does not have.
func subscribersDef() collectionDef {
	self := rule(authenticatedRule + " && id = @request.auth.id")
	return collectionDef{name: subscribersCollection, kind: "auth", list: self, view: self, rows: constant(userCount),
		row: func(e *env, k int) map[string]any {
			u := e.subscribers()[k]
			return map[string]any{"id": u.id, "email": u.email, "password": u.password, "passwordConfirm": u.password, "verified": true}
		}}
}

func (e *env) subscribers() []user {
	accounts := make([]user, len(e.users))
	for i, u := range e.users {
		accounts[i] = user{id: recordID(itemPrefix(subscribersCollection), i), email: u.email, password: u.password}
	}
	return accounts
}

func itemPrefix(collection string) string {
	return map[string]string{deletesCollection: "x", parentsCollection: "f", childrenCollection: "d", publicCollection: "l",
		authenticatedCollection: "a", ownedCollection: "o", relatedCollection: "r", subscribersCollection: "w", rlsCollection: "s"}[collection]
}

// seededItem returns the row k that prepare writes to the collection.
func (e *env) seededItem(collection string, k int) item {
	row := e.fx.item(itemPrefix(collection), k)
	if collection == relatedCollection {
		row.OwnerID, row.PostID = "", postID(k)
	}
	return row
}

func itemBody(i item) map[string]any {
	body := map[string]any{"id": i.ID, "title": i.Title}
	if i.OwnerID != "" {
		body["owner_id"] = i.OwnerID
	}
	if i.PostID != "" {
		body["post_id"] = i.PostID
	}
	return body
}

func (d collectionDef) definition(ids map[string]string) request {
	body := map[string]any{"name": d.name, "type": "base", "listRule": d.list, "viewRule": d.view}
	if d.kind != "" {
		body["type"] = d.kind
	}
	if d.kind == "view" {
		body["viewQuery"] = d.query
		return request{method: http.MethodPost, path: "/api/collections", body: body}
	}
	fields := make([]map[string]any, len(d.fields))
	for i, field := range d.fields {
		resolved := make(map[string]any, len(field))
		for key, value := range field {
			resolved[key] = value
		}
		if target, ok := field["collectionId"].(string); ok {
			resolved["collectionId"] = ids[target]
		}
		fields[i] = resolved
	}
	body["fields"], body["createRule"], body["updateRule"], body["deleteRule"] = fields, d.create, d.update, d.del
	if len(d.indexes) > 0 {
		body["indexes"] = d.indexes
	}
	if d.kind == "auth" {
		body["passwordAuth"] = map[string]any{"enabled": true, "identityFields": []string{"email"}}
	}
	return request{method: http.MethodPost, path: "/api/collections", body: body}
}
