package main

import (
	"context"
	"net/http"
	"strconv"
)

// listItems lists a page of a seeded sh_* collection and expects exactly want.
func (e *env) listItems(ctx context.Context, collection, token string, page int, want []item) outcome {
	q := query("page", strconv.Itoa(page), "perPage", strconv.Itoa(listSize), "sort", "id", "skipTotal", "1")
	r := e.api.do(ctx, request{method: http.MethodGet, path: recordsPath(collection) + "?" + q.Encode(), token: token})
	return evaluate("LIST "+collection, r, http.StatusOK, func(body []byte) error { return verifyItems(body, want) })
}

func verifyItems(body []byte, want []item) error {
	page, err := decode[listPage[item]](body)
	if err != nil {
		return err
	}
	allowed := make(map[string]bool, len(want))
	for _, w := range want {
		allowed[w.ID] = true
	}
	for _, got := range page.Items {
		if !allowed[got.ID] {
			return errForeignRecord
		}
	}
	if len(page.Items) != len(want) {
		return errMismatch
	}
	for i := range want {
		if page.Items[i] != want[i] {
			return errMismatch
		}
	}
	return nil
}

func (e *env) itemPage(collection string, page int) []item {
	var want []item
	for k := (page - 1) * listSize; k < min(page*listSize, e.rows(collection)); k++ {
		want = append(want, e.seededItem(collection, k))
	}
	return want
}

// sharedList lists a random page of a collection that every allowed caller sees in full.
func (e *env) sharedList(collection string, anonymous bool) operation {
	return func(ctx context.Context, w *worker) outcome {
		token := ""
		if !anonymous {
			token = e.users[pickUser(w)].token
		}
		page := 1 + w.rng.IntN(e.rows(collection)/listSize)
		return e.listItems(ctx, collection, token, page, e.itemPage(collection, page))
	}
}

// deepPaginate reads the last tenth of the pages of the public collection. The
// canonical collections are split by tenant and are too shallow for this.
func (e *env) deepPaginate(ctx context.Context, w *worker) outcome {
	pages := e.rows(publicCollection) / listSize
	page := pages - w.rng.IntN(max(pages/10, 1))
	return e.listItems(ctx, publicCollection, "", page, e.itemPage(publicCollection, page))
}

// ownList sends an unfiltered list: only the rule limits it to the caller's records.
func (e *env) ownList(collection string) operation {
	return func(ctx context.Context, w *worker) outcome {
		u := pickUser(w)
		return e.listItems(ctx, collection, e.users[u].token, 1, e.ownItems(collection, u))
	}
}

// ownItems returns the first page of the records that the rule grants to the user.
func (e *env) ownItems(collection string, u int) []item {
	var want []item
	for k := range e.rows(collection) {
		if len(want) == listSize {
			break
		}
		if e.itemOwner(collection, k) == u {
			want = append(want, e.seededItem(collection, k))
		}
	}
	return want
}

func (e *env) itemOwner(collection string, k int) int {
	if collection == relatedCollection {
		return e.fx.owner(k)
	}
	return k % userCount
}

// tenantList sends an unfiltered list of the canonical posts.
func (e *env) tenantList(ctx context.Context, w *worker) outcome {
	return e.listPage(ctx, "LIST posts by tenant rule", pickUser(w), 1, -1)
}
