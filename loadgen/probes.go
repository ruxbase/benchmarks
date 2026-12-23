package main

import (
	"context"
	"errors"
	"fmt"
	"net/http"
)

// probeCanonical covers every scenario on the canonical posts. Its rules are the
// same for all of them, so one execution is shared.
func probeCanonical(ctx context.Context, c *checker) error {
	if c.canonical == nil {
		allowed, refused := c.allowed, c.refused
		err := canonicalProbes(ctx, c)
		c.canonical = &canonicalResult{err, c.allowed - allowed, c.refused - refused}
		return err
	}
	c.allowed += c.canonical.allowed
	c.refused += c.canonical.refused
	return c.canonical.err
}

func canonicalProbes(ctx context.Context, c *checker) error {
	const owner, colleague, stranger = 0, 1, 2 // colleague shares the tenant of the owner
	e := c.e
	own, foreign := e.fx.post(0), e.fx.post(1)
	path, foreignPath := recordsPath(postsCollection)+"/"+own.ID, recordsPath(postsCollection)+"/"+foreign.ID
	list := recordsPath(postsCollection) + "?perPage=20&sort=id"
	same := func(want post) func(post) bool { return func(got post) bool { return got.equal(want) } }

	for user, what := range map[int]string{owner: "own post", colleague: "post of the same tenant"} {
		if err := allowJSON(c, "read "+what, e.send(ctx, http.MethodGet, path, user, nil), same(own)); err != nil {
			return err
		}
	}
	if err := allowJSON(c, "tenant list", e.send(ctx, http.MethodGet, list, owner, nil), func(page listPage[post]) bool {
		return page.TotalItems == e.fx.perTenant() && len(page.Items) == min(listSize, e.fx.perTenant()) && page.Items[0].TenantID == own.TenantID
	}); err != nil {
		return err
	}
	title := map[string]any{"title": "refused " + e.tag}
	if err := c.refuseAll(map[string]reply{
		"cross-tenant read":        e.send(ctx, http.MethodGet, foreignPath, owner, nil),
		"reverse cross-tenant":     e.send(ctx, http.MethodGet, path, stranger, nil),
		"anonymous read":           c.anonymous(ctx, http.MethodGet, path, nil),
		"cross-tenant update":      e.send(ctx, http.MethodPatch, path, stranger, title),
		"non-author update":        e.send(ctx, http.MethodPatch, path, colleague, title),
		"anonymous update":         c.anonymous(ctx, http.MethodPatch, path, title),
		"tenant reassignment":      e.send(ctx, http.MethodPatch, path, owner, map[string]any{"tenant_id": foreign.TenantID}),
		"author reassignment":      e.send(ctx, http.MethodPatch, path, owner, map[string]any{"author_id": userID(colleague)}),
		"create in canonical data": e.send(ctx, http.MethodPost, recordsPath(postsCollection), owner, postBody(e.newPost(0, owner))),
		"delete of canonical data": e.send(ctx, http.MethodDelete, path, owner, nil),
	}); err != nil {
		return err
	}
	if err := c.refuseList("anonymous list", c.anonymous(ctx, http.MethodGet, list, nil)); err != nil {
		return err
	}
	if err := allowJSON(c, "post after the refused writes", c.admin.do(ctx, http.MethodGet, path, nil), same(own)); err != nil {
		return err
	}
	return updateAndRestore(ctx, c, own, path)
}

func updateAndRestore(ctx context.Context, c *checker, own post, path string) error {
	changed := own
	changed.Title = "Authorized " + c.e.tag
	for _, want := range []post{changed, own} {
		if err := allowJSON(c, "own update", c.e.send(ctx, http.MethodPatch, path, 0, map[string]any{"title": want.Title}),
			func(got post) bool { return got.equal(want) }); err != nil {
			return err
		}
		if err := allowJSON(c, "stored own update", c.admin.do(ctx, http.MethodGet, path, nil),
			func(got post) bool { return got.equal(want) }); err != nil {
			return err
		}
	}
	return nil
}

func probeCreatedPosts(ctx context.Context, c *checker) error {
	const owner, colleague, stranger = 0, 1, 2
	e, collection := c.e, recordsPath(createdPosts)
	k, _ := e.nextUser()
	want := e.newPost(k, owner)
	var created post
	if err := allowJSON(c, "own create", e.send(ctx, http.MethodPost, collection, owner, postBody(want)), func(got post) bool {
		created = got
		return verifyCreated(got, want) == nil
	}); err != nil {
		return err
	}
	path := collection + "/" + created.ID
	forged := e.newPost(k+1, colleague)
	otherTenant := e.newPost(k+2, stranger)
	if err := c.refuseAll(map[string]reply{
		"create for another author": e.send(ctx, http.MethodPost, collection, owner, postBody(forged)),
		"create in another tenant":  e.send(ctx, http.MethodPost, collection, owner, postBody(otherTenant)),
		"anonymous create":          c.anonymous(ctx, http.MethodPost, collection, postBody(forged)),
		"cross-tenant read":         e.send(ctx, http.MethodGet, path, stranger, nil),
		"non-author update":         e.send(ctx, http.MethodPatch, path, colleague, map[string]any{"title": "refused"}),
		"non-author delete":         e.send(ctx, http.MethodDelete, path, colleague, nil),
	}); err != nil {
		return err
	}
	for _, refused := range []post{forged, otherTenant} {
		if err := c.notStored(ctx, createdPosts, refused.Title); err != nil {
			return err
		}
	}
	if err := allowJSON(c, "post after the refused writes", c.admin.do(ctx, http.MethodGet, path, nil),
		func(got post) bool { return got.equal(created) }); err != nil {
		return err
	}
	return c.removeOwn(ctx, path, owner)
}

// removeOwn deletes a probe record as its owner and requires that it is gone.
func (c *checker) removeOwn(ctx context.Context, path string, owner int) error {
	if _, err := c.allow("own delete", c.e.send(ctx, http.MethodDelete, path, owner, nil), http.StatusNoContent); err != nil {
		return err
	}
	if r := c.admin.do(ctx, http.MethodGet, path, nil); r.err != nil || r.status != http.StatusNotFound {
		return errors.New("own delete: the record is still stored")
	}
	return nil
}

// probeOwned covers the collections whose rules compare owner_id with the caller.
func probeOwned(collection, stamp string) probe {
	return func(ctx context.Context, c *checker) error {
		const owner, other = 0, 1
		e, records := c.e, recordsPath(collection)
		want := item{OwnerID: userID(owner), Title: "Probe " + e.tag}
		if stamp != "" {
			want.Stamp = stamp + want.Title
		}
		body := map[string]any{"owner_id": want.OwnerID, "title": want.Title}
		if err := allowJSON(c, "own create", e.send(ctx, http.MethodPost, records, owner, body), func(got item) bool {
			want.ID = got.ID
			return got == want
		}); err != nil {
			return err
		}
		path, forged := records+"/"+want.ID, map[string]any{"owner_id": want.OwnerID, "title": "Forged " + e.tag}
		if err := c.refuseAll(map[string]reply{
			"create for another owner": e.send(ctx, http.MethodPost, records, other, forged),
			"anonymous create":         c.anonymous(ctx, http.MethodPost, records, forged),
			"read by another user":     e.send(ctx, http.MethodGet, path, other, nil),
			"anonymous read":           c.anonymous(ctx, http.MethodGet, path, nil),
			"update by another user":   e.send(ctx, http.MethodPatch, path, other, map[string]any{"title": "refused"}),
			"delete by another user":   e.send(ctx, http.MethodDelete, path, other, nil),
		}); err != nil {
			return err
		}
		if err := c.refuseList("anonymous list", c.anonymous(ctx, http.MethodGet, records, nil)); err != nil {
			return err
		}
		if err := allowJSON(c, "list of another user", e.send(ctx, http.MethodGet, records+"?perPage=200", other, nil), func(page listPage[item]) bool {
			for _, got := range page.Items {
				if got.OwnerID != userID(other) {
					return false
				}
			}
			return true
		}); err != nil {
			return err
		}
		if err := c.notStored(ctx, collection, "Forged "+e.tag); err != nil {
			return err
		}
		if err := allowJSON(c, "record after the refused writes", c.admin.do(ctx, http.MethodGet, path, nil),
			func(got item) bool { return got == want }); err != nil {
			return err
		}
		return c.removeOwn(ctx, path, owner)
	}
}

// probeCascade deletes a parent created for the probe, never one of the pool.
func probeCascade(ctx context.Context, c *checker) error {
	const owner, other = 0, 1
	e := c.e
	create := func(collection string, extra map[string]any) (item, error) {
		var got item
		body := map[string]any{"owner_id": userID(owner), "title": "Cascade " + e.tag}
		for key, value := range extra {
			body[key] = value
		}
		err := allowJSON(c, "create in "+collection, e.send(ctx, http.MethodPost, recordsPath(collection), owner, body), func(i item) bool {
			got = i
			return i.ID != ""
		})
		return got, err
	}
	parent, err := create(parentsCollection, nil)
	if err != nil {
		return err
	}
	child, err := create(childrenCollection, map[string]any{"parent_id": parent.ID})
	if err != nil {
		return err
	}
	parentPath, childPath := recordsPath(parentsCollection)+"/"+parent.ID, recordsPath(childrenCollection)+"/"+child.ID
	if err := c.refuse("delete of a parent by another user", e.send(ctx, http.MethodDelete, parentPath, other, nil)); err != nil {
		return err
	}
	if _, err := c.allow("child after the refused delete", c.admin.do(ctx, http.MethodGet, childPath, nil), http.StatusOK); err != nil {
		return err
	}
	if err := c.removeOwn(ctx, parentPath, owner); err != nil {
		return err
	}
	if r := c.admin.do(ctx, http.MethodGet, childPath, nil); r.err != nil || r.status != http.StatusNotFound {
		return errors.New("the child of the deleted parent is still stored")
	}
	return nil
}

// probeBatch requires that a batch with one forbidden create stores nothing.
func probeBatch(ctx context.Context, c *checker) error {
	const owner, other = 0, 1
	k, _ := c.e.nextUser()
	valid, forged := c.e.newPost(k+1000, owner), c.e.newPost(k+1001, other)
	var requests []map[string]any
	for _, p := range []post{valid, forged} {
		requests = append(requests, map[string]any{"method": http.MethodPost, "url": recordsPath(createdPosts), "body": postBody(p)})
	}
	if err := c.refuse("batch with a forbidden create", c.e.send(ctx, http.MethodPost, "/api/batch", owner, map[string]any{"requests": requests})); err != nil {
		return err
	}
	if err := c.notStored(ctx, createdPosts, valid.Title); err != nil {
		return err
	}
	return c.notStored(ctx, createdPosts, forged.Title)
}

// probeShared covers the collections that every caller, or every signed-in
// caller, can read but only owners can change.
func probeShared(collection string, anonymousReads bool) probe {
	return func(ctx context.Context, c *checker) error {
		const owner, other = 0, 1
		e, want := c.e, c.e.seededItem(collection, owner)
		path := recordsPath(collection) + "/" + want.ID
		same := func(got item) bool { return got == want }
		if err := allowJSON(c, "read by another user", e.send(ctx, http.MethodGet, path, other, nil), same); err != nil {
			return err
		}
		if anonymousReads {
			if err := allowJSON(c, "anonymous read", c.anonymous(ctx, http.MethodGet, path, nil), same); err != nil {
				return err
			}
		} else if err := errors.Join(c.refuse("anonymous read", c.anonymous(ctx, http.MethodGet, path, nil)),
			c.refuseList("anonymous list", c.anonymous(ctx, http.MethodGet, recordsPath(collection), nil))); err != nil {
			return err
		}
		forged := map[string]any{"owner_id": userID(owner), "title": "Forged " + e.tag}
		if err := c.refuseAll(map[string]reply{
			"anonymous create":         c.anonymous(ctx, http.MethodPost, recordsPath(collection), forged),
			"create for another owner": e.send(ctx, http.MethodPost, recordsPath(collection), other, forged),
			"anonymous update":         c.anonymous(ctx, http.MethodPatch, path, forged),
			"update by another user":   e.send(ctx, http.MethodPatch, path, other, forged),
			"delete by another user":   e.send(ctx, http.MethodDelete, path, other, nil),
		}); err != nil {
			return err
		}
		if err := c.notStored(ctx, collection, "Forged "+e.tag); err != nil {
			return err
		}
		return allowJSON(c, "record after the refused writes", c.admin.do(ctx, http.MethodGet, path, nil), same)
	}
}

// probeRelated covers the rule through the relation to the canonical post.
func probeRelated(ctx context.Context, c *checker) error {
	const owner, colleague, stranger = 0, 1, 2
	want := c.e.seededItem(relatedCollection, 0) // post 0 belongs to user 0
	path := recordsPath(relatedCollection) + "/" + want.ID
	if err := allowJSON(c, "read by the author of the related post", c.e.send(ctx, http.MethodGet, path, owner, nil),
		func(got item) bool { return got == want }); err != nil {
		return err
	}
	if err := c.refuseAll(map[string]reply{
		"read by a colleague":    c.e.send(ctx, http.MethodGet, path, colleague, nil),
		"read by another tenant": c.e.send(ctx, http.MethodGet, path, stranger, nil),
		"anonymous read":         c.anonymous(ctx, http.MethodGet, path, nil),
		"delete by the author":   c.e.send(ctx, http.MethodDelete, path, owner, nil),
	}); err != nil {
		return err
	}
	if err := c.refuseList("anonymous list", c.anonymous(ctx, http.MethodGet, recordsPath(relatedCollection), nil)); err != nil {
		return err
	}
	return allowJSON(c, "record after the refused delete", c.admin.do(ctx, http.MethodGet, path, nil), func(got item) bool { return got == want })
}

// probeStrictRLS requires that PostgreSQL policies, not only the API, enforce the
// rule. The mode is the server setting RUXBASE_RLS_STRICT (core/rls.go); no API
// can change it, and apis/collection_rls.go reports it.
func probeStrictRLS(ctx context.Context, c *checker) error {
	state, err := c.admin.rlsState(ctx, rlsCollection)
	if err != nil {
		return err
	}
	if !state.Strict {
		return fmt.Errorf("%w: strict RLS is a start-up setting of the server (RUXBASE_RLS_STRICT=true) that the API cannot change, and this server reports strict=false", errUnsupported)
	}
	if state.ApplyStatus != "applied" {
		return errors.New("the RLS policies of " + rlsCollection + " are not applied")
	}
	c.allowed++
	return nil
}
