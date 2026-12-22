package main

import (
	"context"
	"encoding/json"
	"net/http"
	"strconv"
)

type category struct {
	ID       string `json:"id"`
	TenantID string `json:"tenant_id"`
	Name     string `json:"name"`
}

type expandedPost struct {
	post
	Expand struct {
		Category *category `json:"category_id"`
	} `json:"expand"`
}

type expandedComment struct {
	comment
	Expand struct {
		Post *expandedPost `json:"post_id"`
	} `json:"expand"`
}

func (e *env) expand(ctx context.Context, w *worker) outcome {
	return e.listComments(ctx, w, "post_id", false)
}

func (e *env) expandNested(ctx context.Context, w *worker) outcome {
	return e.listComments(ctx, w, "post_id.category_id", true)
}

func (e *env) listComments(ctx context.Context, w *worker, expand string, nested bool) outcome {
	u := pickUser(w)
	pages := (e.fx.perTenant() + listSize - 1) / listSize
	page := 1 + w.rng.IntN(pages)
	want := e.pageByID(userTenant(u), page) // comment i belongs to post i
	q := query("page", strconv.Itoa(page), "perPage", strconv.Itoa(listSize), "sort", "id", "skipTotal", "1", "expand", expand)
	r := e.api.do(ctx, request{method: http.MethodGet, path: recordsPath(commentsCollection) + "?" + q.Encode(), token: e.users[u].token})
	return evaluate("LIST comments with "+expand, r, http.StatusOK, func(body []byte) error {
		return e.verifyComments(body, want, nested)
	})
}

func (e *env) verifyComments(body []byte, want []int, nested bool) error {
	page, err := decode[listPage[expandedComment]](body)
	if err != nil {
		return err
	}
	if len(page.Items) != len(want) {
		return errMismatch
	}
	for j, i := range want {
		got := page.Items[j]
		if got.TenantID != "" && got.TenantID != tenantID(i%tenantCount) {
			return errForeignRecord
		}
		if got.comment != e.fx.comment(i) || got.Expand.Post == nil || !got.Expand.Post.equal(e.fx.post(i)) {
			return errMismatch
		}
		if !nested {
			continue
		}
		c := e.fx.category(i)
		if got.Expand.Post.Expand.Category == nil ||
			*got.Expand.Post.Expand.Category != (category{recordID("g", c), tenantID(i % tenantCount), e.fx.categoryName(c)}) {
			return errMismatch
		}
	}
	return nil
}

// statsRow is a row of the sh_post_stats view: the posts grouped by category.
type statsRow struct {
	ID       string      `json:"id"`
	TenantID string      `json:"tenant_id"`
	Total    json.Number `json:"total"`
	SumN     json.Number `json:"sum_n"`
}

func (e *env) aggregate(ctx context.Context, w *worker) outcome {
	u := pickUser(w)
	q := query("perPage", strconv.Itoa(listSize), "sort", "id", "skipTotal", "1")
	r := e.api.do(ctx, request{method: http.MethodGet, path: recordsPath(statsView) + "?" + q.Encode(), token: e.users[u].token})
	return evaluate("LIST post statistics", r, http.StatusOK, func(body []byte) error {
		return e.verifyStats(body, userTenant(u))
	})
}

func (e *env) verifyStats(body []byte, tenant int) error {
	page, err := decode[listPage[statsRow]](body)
	if err != nil {
		return err
	}
	var totals, sums [4]float64
	for _, i := range e.fx.byN[tenant] {
		c := e.fx.category(int(i)) % 4
		totals[c]++
		sums[c] += float64(e.fx.n(int(i)))
	}
	if len(page.Items) != len(totals) {
		return errMismatch
	}
	for c, got := range page.Items {
		if got.TenantID != tenantID(tenant) {
			return errForeignRecord
		}
		total, totalErr := got.Total.Float64()
		sum, sumErr := got.SumN.Float64()
		if got.ID != recordID("g", tenant*4+c) || totalErr != nil || sumErr != nil || total != totals[c] || sum != sums[c] {
			return errMismatch
		}
	}
	return nil
}
