package main

import (
	"context"
	"errors"
	"fmt"
	"net/http"
	"net/url"
	"sort"
	"strconv"
	"strings"
)

// errForeignRecord marks a response with a record that the caller must not see.
var errForeignRecord = errors.New("record of another tenant or owner returned")

const (
	postsCollection    = "bench_posts"
	commentsCollection = "bench_comments"
	filterWindow       = 50_000 // width of the n range of the filtered scenario
	sortPages          = 5
	termStart, termEnd = 6, 16 // the digest characters that text_search looks for
)

func (e *env) readPost(ctx context.Context, userIndex, i int) outcome {
	acked := e.patches.acked(i)
	r := e.api.do(ctx, request{method: http.MethodGet, path: recordsPath(postsCollection) + "/" + postID(i), token: e.users[userIndex].token})
	return evaluate("GET post", r, http.StatusOK, func(body []byte) error {
		got, err := decode[post](body)
		if err != nil {
			return err
		}
		return expect(e.patches.matches(got, i, acked))
	})
}

// readOne reads the same record of each user again and again (hot rows).
func (e *env) readOne(ctx context.Context, w *worker) outcome {
	u := pickUser(w)
	return e.readPost(ctx, u, e.fx.tenantPost(userTenant(u), u%2))
}

// randomRead reads any record of the user's tenant.
func (e *env) randomRead(ctx context.Context, w *worker) outcome {
	u := pickUser(w)
	return e.readPost(ctx, u, e.fx.tenantPost(userTenant(u), w.rng.IntN(e.fx.perTenant())))
}

// listPosts expects exactly the posts want, in that order. total is -1 with skipTotal.
func (e *env) listPosts(ctx context.Context, label string, userIndex int, q url.Values, want []int, total int) outcome {
	acked := make([]int, len(want))
	for j, i := range want {
		acked[j] = e.patches.acked(i)
	}
	if total < 0 {
		q.Set("skipTotal", "1")
	}
	r := e.api.do(ctx, request{method: http.MethodGet, path: recordsPath(postsCollection) + "?" + q.Encode(), token: e.users[userIndex].token})
	return evaluate(label, r, http.StatusOK, func(body []byte) error {
		page, err := decode[listPage[post]](body)
		if err != nil {
			return err
		}
		for _, got := range page.Items {
			if got.TenantID != "" && got.TenantID != tenantID(userTenant(userIndex)) {
				return errForeignRecord
			}
		}
		if len(page.Items) != len(want) || page.TotalItems != total {
			return errMismatch
		}
		for j, i := range want {
			if !e.patches.matches(page.Items[j], i, acked[j]) {
				return errMismatch
			}
		}
		return nil
	})
}

// pageByID returns the expected posts of a tenant page ordered by id.
func (e *env) pageByID(tenant, page int) []int {
	var want []int
	for b := (page - 1) * listSize; b < min(page*listSize, e.fx.perTenant()); b++ {
		want = append(want, e.fx.tenantPost(tenant, b))
	}
	return want
}

func (e *env) listPage(ctx context.Context, label string, u, page, total int) outcome {
	q := query("page", strconv.Itoa(page), "perPage", strconv.Itoa(listSize), "sort", "id")
	return e.listPosts(ctx, label, u, q, e.pageByID(userTenant(u), page), total)
}

func (e *env) list(ctx context.Context, w *worker) outcome {
	return e.listPage(ctx, "LIST posts", pickUser(w), 1, -1)
}

func (e *env) listTotal(ctx context.Context, w *worker) outcome {
	return e.listPage(ctx, "LIST posts with total", pickUser(w), 1, e.fx.perTenant())
}

func (e *env) paginate(ctx context.Context, w *worker) outcome {
	pages := (e.fx.perTenant() + listSize - 1) / listSize
	return e.listPage(ctx, "LIST posts page", pickUser(w), 1+w.rng.IntN(pages), -1)
}

// lowerBound returns the position of the first tenant post with n >= value.
func (e *env) lowerBound(tenant int, value int64) int {
	order := e.fx.byN[tenant]
	return sort.Search(len(order), func(j int) bool { return e.fx.n(int(order[j])) >= value })
}

// scan returns the first listSize posts ordered by n, id that satisfy keep.
func (e *env) scan(tenant int, from int64, keep func(i int) bool) []int {
	var want []int
	order := e.fx.byN[tenant]
	for j := e.lowerBound(tenant, from); j < len(order) && len(want) < listSize; j++ {
		if keep(int(order[j])) {
			want = append(want, int(order[j]))
		}
	}
	return want
}

// pickPost returns a random post of the tenant, so that every filter has a match.
func (e *env) pickPost(w *worker, tenant int) int {
	return e.fx.tenantPost(tenant, w.rng.IntN(e.fx.perTenant()))
}

func filterQuery(filter, order string) url.Values {
	return query("perPage", strconv.Itoa(listSize), "sort", order, "filter", filter)
}

// filtered is a range on the indexed (tenant_id, n).
func (e *env) filtered(ctx context.Context, w *worker) outcome {
	u := pickUser(w)
	from := e.fx.n(e.pickPost(w, userTenant(u)))
	want := e.scan(userTenant(u), from, func(i int) bool { return e.fx.n(i) < from+filterWindow })
	return e.listPosts(ctx, "LIST posts by n range", u,
		filterQuery(fmt.Sprintf("n >= %d && n < %d", from, from+filterWindow), "n,id"), want, -1)
}

// filterNonIndexed is an equality on title, which has no index.
func (e *env) filterNonIndexed(ctx context.Context, w *worker) outcome {
	u := pickUser(w)
	i := e.pickPost(w, userTenant(u))
	return e.listPosts(ctx, "LIST posts by title", u, filterQuery(fmt.Sprintf("title = %q", e.patches.title(i, 0)), "id"), []int{i}, -1)
}

func (e *env) filterMulti(ctx context.Context, w *worker) outcome {
	u := pickUser(w)
	i := e.pickPost(w, userTenant(u))
	from, category, published := e.fx.n(i), e.fx.category(i), e.fx.published(i)
	want := e.scan(userTenant(u), from, func(j int) bool { return e.fx.category(j) == category && e.fx.published(j) == published })
	return e.listPosts(ctx, "LIST posts by three fields", u,
		filterQuery(fmt.Sprintf("published = %t && category_id = %q && n >= %d", published, recordID("g", category), from), "n,id"), want, -1)
}

func (e *env) sorted(ctx context.Context, w *worker) outcome {
	u := pickUser(w)
	order := e.fx.byN[userTenant(u)]
	pages := min(sortPages, (len(order)+listSize-1)/listSize)
	page := 1 + w.rng.IntN(pages)
	var want []int
	for j := len(order) - 1 - (page-1)*listSize; j >= 0 && len(want) < listSize; j-- {
		want = append(want, int(order[j]))
	}
	return e.listPosts(ctx, "LIST posts sorted by n", u,
		query("page", strconv.Itoa(page), "perPage", strconv.Itoa(listSize), "sort", "-n,-id"), want, -1)
}

// textSearch looks for a substring of the title (LIKE). A second title with the
// same ten hexadecimal characters is possible, so the page is checked row by row.
func (e *env) textSearch(ctx context.Context, w *worker) outcome {
	u := pickUser(w)
	i := e.pickPost(w, userTenant(u))
	term := e.fx.hex(i)[termStart:termEnd]
	q := filterQuery(fmt.Sprintf("title ~ %q", term), "id")
	q.Set("skipTotal", "1")
	r := e.api.do(ctx, request{method: http.MethodGet, path: recordsPath(postsCollection) + "?" + q.Encode(), token: e.users[u].token})
	return evaluate("LIST posts by text", r, http.StatusOK, func(body []byte) error {
		return e.verifySearch(body, userTenant(u), i, term)
	})
}

func (e *env) verifySearch(body []byte, tenant, picked int, term string) error {
	page, err := decode[listPage[post]](body)
	if err != nil {
		return err
	}
	found, previous := false, ""
	for _, got := range page.Items {
		i, err := strconv.ParseInt(strings.TrimPrefix(got.ID, "p"), 16, 64)
		if err != nil || i < 0 || int(i) >= e.fx.posts || !got.equal(e.fx.post(int(i))) || !strings.Contains(got.Title, term) || got.ID <= previous {
			return errMismatch
		}
		if int(i)%tenantCount != tenant {
			return errForeignRecord
		}
		found, previous = found || int(i) == picked, got.ID
	}
	return expect(found)
}

// count asks only for the number of matching records.
func (e *env) count(ctx context.Context, w *worker) outcome {
	u := pickUser(w)
	below := e.fx.n(e.pickPost(w, userTenant(u))) + 1
	q := query("page", "1", "perPage", "1", "fields", "id", "filter", fmt.Sprintf("n < %d", below))
	r := e.api.do(ctx, request{method: http.MethodGet, path: recordsPath(postsCollection) + "?" + q.Encode(), token: e.users[u].token})
	return evaluate("COUNT posts", r, http.StatusOK, func(body []byte) error {
		page, err := decode[listPage[post]](body)
		if err != nil {
			return err
		}
		return expect(page.TotalItems == e.lowerBound(userTenant(u), below) && len(page.Items) == 1)
	})
}
