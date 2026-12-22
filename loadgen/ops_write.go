package main

import (
	"context"
	"errors"
	"fmt"
	"net/http"
	"regexp"
	"strings"
)

var generatedID = regexp.MustCompile(`^[a-z0-9]{15}$`)

var errNotPersisted = errors.New("acknowledged write is not visible")

func (e *env) send(ctx context.Context, method, path string, userIndex int, body any) reply {
	return e.api.do(ctx, request{method: method, path: path, token: e.users[userIndex].token, body: body})
}

func noBody(body []byte) error { return expect(len(body) == 0) }

// newPost is the k-th post written by the user in this process.
func (e *env) newPost(k, userIndex int) post {
	digest := e.written("post", k)
	n, published := int64(k%1_000_000), k%4 != 0
	return post{
		TenantID: tenantID(userTenant(userIndex)), AuthorID: userID(userIndex),
		CategoryID: recordID("g", userTenant(userIndex)*4+k%4), Title: "New " + digest[:27],
		Body: strings.Repeat(digest, 4), N: &n, Published: &published,
	}
}

func postBody(p post) map[string]any {
	return map[string]any{"tenant_id": p.TenantID, "author_id": p.AuthorID, "category_id": p.CategoryID,
		"title": p.Title, "body": p.Body, "n": *p.N, "published": *p.Published}
}

// verifyCreated checks the echo of a created post, whose id the server chose.
func verifyCreated(got, want post) error {
	want.ID = got.ID
	return expect(generatedID.MatchString(got.ID) && got.equal(want))
}

func (e *env) ackPost(userIndex int, id string, want post) {
	want.ID = id
	e.acks.add(func(ctx context.Context) error {
		got, err := decode[post](e.send(ctx, http.MethodGet, recordsPath(createdPosts)+"/"+id, userIndex, nil).body)
		if err != nil || !got.equal(want) {
			return errNotPersisted
		}
		return nil
	})
}

func (e *env) create(ctx context.Context, _ *worker) outcome {
	k, u := e.nextUser()
	want := e.newPost(k, u)
	r := e.send(ctx, http.MethodPost, recordsPath(createdPosts), u, postBody(want))
	var id string
	o := evaluate("POST post", r, http.StatusOK, func(body []byte) error {
		got, err := decode[post](body)
		if err != nil {
			return err
		}
		id = got.ID
		return verifyCreated(got, want)
	})
	if o.kind == outcomeValid {
		e.ackPost(u, id, want)
	}
	return o
}

type batchResult struct {
	Status int  `json:"status"`
	Body   post `json:"body"`
}

// batchCreate creates options.batch_size posts in one transaction: one operation.
func (e *env) batchCreate(ctx context.Context, _ *worker) outcome {
	size := orDefault(e.spec.Options.BatchSize, defaultBatch)
	k, u := e.nextUser()
	want := make([]post, size)
	requests := make([]map[string]any, size)
	for j := range want {
		want[j] = e.newPost(k*size+j, u)
		requests[j] = map[string]any{"method": http.MethodPost, "url": recordsPath(createdPosts), "body": postBody(want[j])}
	}
	r := e.send(ctx, http.MethodPost, "/api/batch", u, map[string]any{"requests": requests})
	var results []batchResult
	o := evaluate("POST batch", r, http.StatusOK, func(body []byte) error {
		var err error
		if results, err = decode[[]batchResult](body); err != nil {
			return err
		}
		return verifyBatch(results, want)
	})
	if o.kind == outcomeValid {
		e.ackPost(u, results[k%size].Body.ID, want[k%size])
	}
	return o
}

func verifyBatch(results []batchResult, want []post) error {
	if len(results) != len(want) {
		return errMismatch
	}
	ids := map[string]bool{}
	for j, got := range results {
		if got.Status != http.StatusOK || ids[got.Body.ID] || verifyCreated(got.Body, want[j]) != nil {
			return errMismatch
		}
		ids[got.Body.ID] = true
	}
	return nil
}

// patch changes the title of a post of its author.
func (e *env) patch(ctx context.Context, _ *worker) outcome {
	l, ok := e.patches.acquire()
	if !ok {
		return outcome{kind: outcomeExhausted}
	}
	title := e.patches.title(l.post, l.generation)
	want := e.fx.post(l.post)
	want.Title = title
	r := e.send(ctx, http.MethodPatch, recordsPath(postsCollection)+"/"+want.ID, e.fx.owner(l.post), map[string]any{"title": title})
	o := evaluate("PATCH post", r, http.StatusOK, func(body []byte) error { return verifyEcho(body, want) })
	e.patches.release(l, o.kind == outcomeValid)
	if o.kind == outcomeValid {
		e.ackPatch(l.post)
	}
	return o
}

func verifyEcho(body []byte, want post) error {
	got, err := decode[post](body)
	if err != nil {
		return err
	}
	return expect(got.equal(want))
}

func (e *env) ackPatch(i int) {
	e.acks.add(func(ctx context.Context) error {
		if e.readPost(ctx, e.fx.owner(i), i).kind != outcomeValid {
			return errNotPersisted
		}
		return nil
	})
}

// patchMulti changes the four fields that the canonical update rule allows.
func (e *env) patchMulti(ctx context.Context, _ *worker) outcome {
	l, ok := e.patches.acquire()
	if !ok {
		return outcome{kind: outcomeExhausted}
	}
	want := e.multiPatched(l)
	r := e.send(ctx, http.MethodPatch, recordsPath(postsCollection)+"/"+want.ID, e.fx.owner(l.post),
		map[string]any{"title": want.Title, "body": want.Body, "n": *want.N, "published": *want.Published})
	o := evaluate("PATCH four post fields", r, http.StatusOK, func(body []byte) error { return verifyEcho(body, want) })
	e.patches.release(l, o.kind == outcomeValid)
	if o.kind == outcomeValid {
		e.acks.add(func(ctx context.Context) error {
			got, err := decode[post](e.send(ctx, http.MethodGet, recordsPath(postsCollection)+"/"+want.ID, e.fx.owner(l.post), nil).body)
			// the post may have been patched again since
			latest := e.multiPatched(lease{post: l.post, generation: e.patches.acked(l.post)})
			if err != nil || !got.equal(latest) {
				return errNotPersisted
			}
			return nil
		})
	}
	return o
}

func (e *env) multiPatched(l lease) post {
	want := e.fx.post(l.post)
	digest := e.written("multi", l.post*(defaultPasses+1000)+l.generation)
	n, published := (*want.N+int64(l.generation))%1_000_000, *want.Published != (l.generation%2 == 1)
	want.Title, want.Body, want.N, want.Published = e.patches.title(l.post, l.generation), strings.Repeat(digest, 4), &n, &published
	return want
}

// remove deletes the next record of the single-use pool as its owner.
func (e *env) remove(pool *singlePool, collection, prefix string) operation {
	return func(ctx context.Context, _ *worker) outcome {
		k, ok := pool.take()
		if !ok {
			return outcome{kind: outcomeExhausted}
		}
		u := k % userCount
		path := recordsPath(collection) + "/" + recordID(prefix, k)
		o := evaluate("DELETE "+collection, e.send(ctx, http.MethodDelete, path, u, nil), http.StatusNoContent, noBody)
		if o.kind == outcomeValid {
			e.acks.add(func(ctx context.Context) error { return e.verifyRemoved(ctx, collection, path, k, u) })
		}
		return o
	}
}

// verifyRemoved checks that a deleted record, and the children of a deleted parent, are gone.
func (e *env) verifyRemoved(ctx context.Context, collection, path string, k, u int) error {
	if r := e.send(ctx, http.MethodGet, path, u, nil); r.err != nil || r.status != http.StatusNotFound {
		return errors.New("deleted record is still readable")
	}
	if collection != parentsCollection {
		return nil
	}
	for child := range childrenPerParent {
		id := recordID("d", k*childrenPerParent+child)
		if r := e.send(ctx, http.MethodGet, recordsPath(childrenCollection)+"/"+id, u, nil); r.err != nil || r.status != http.StatusNotFound {
			return errors.New("child of a deleted parent is still readable")
		}
	}
	return nil
}

// createItem creates a record of a simple owned collection. stamp is the value
// that a server-side hook must add ("" without a hook).
func (e *env) createItem(collection, stamp string) operation {
	return func(ctx context.Context, _ *worker) outcome {
		k, u := e.nextUser()
		want := item{OwnerID: userID(u), Title: "New " + e.written(collection, k)[:27]}
		if stamp != "" {
			want.Stamp = stamp + want.Title
		}
		r := e.send(ctx, http.MethodPost, recordsPath(collection), u, map[string]any{"owner_id": want.OwnerID, "title": want.Title})
		o := evaluate("POST "+collection, r, http.StatusOK, func(body []byte) error {
			got, err := decode[item](body)
			if err != nil {
				return err
			}
			want.ID = got.ID
			return expect(generatedID.MatchString(got.ID) && got == want)
		})
		if o.kind == outcomeValid {
			e.acks.add(func(ctx context.Context) error {
				got, err := decode[item](e.send(ctx, http.MethodGet, recordsPath(collection)+"/"+want.ID, u, nil).body)
				if err != nil || got != want {
					return errNotPersisted
				}
				return nil
			})
		}
		return o
	}
}

// mixed sends reads and writes of canonical data in the given proportion. Reads
// are 50% views, 30% lists and 20% range filters; writes are half patches of own
// canonical posts and half creates.
func (e *env) mixed(readPercent int) operation {
	return func(ctx context.Context, w *worker) outcome {
		if w.rng.IntN(100) < readPercent {
			switch kind := w.rng.IntN(100); {
			case kind < 50:
				return e.randomRead(ctx, w)
			case kind < 80:
				return e.list(ctx, w)
			default:
				return e.filtered(ctx, w)
			}
		}
		if w.rng.IntN(2) == 0 {
			return e.patch(ctx, w)
		}
		return e.create(ctx, w)
	}
}

type extensionReply struct {
	Runtime string `json:"runtime"`
	N       int    `json:"n"`
	Square  int    `json:"square"`
	Key     string `json:"key"`
}

func (e *env) extRoute(runtime string) operation {
	return func(ctx context.Context, w *worker) outcome {
		n := w.rng.IntN(1_000_001)
		r := e.api.do(ctx, request{method: http.MethodGet, path: fmt.Sprintf("/api/sh/%s/route?n=%d", runtime, n)})
		return evaluate("GET "+runtime+" route", r, http.StatusOK, func(body []byte) error {
			got, err := decode[extensionReply](body)
			if err != nil {
				return err
			}
			return expect(got == extensionReply{Runtime: runtime, N: n, Square: n * n})
		})
	}
}

func (e *env) extMiddleware(runtime string) operation {
	return func(ctx context.Context, w *worker) outcome {
		key := fmt.Sprintf("k%d", w.rng.IntN(1_000_000))
		r := e.api.do(ctx, request{method: http.MethodGet, path: "/api/sh/" + runtime + "/middleware", header: http.Header{"X-Sh-Key": {key}}})
		return evaluate("GET "+runtime+" middleware", r, http.StatusOK, func(body []byte) error {
			got, err := decode[extensionReply](body)
			if err != nil {
				return err
			}
			return expect(got == extensionReply{Runtime: runtime, Key: runtime + ":" + key})
		})
	}
}
