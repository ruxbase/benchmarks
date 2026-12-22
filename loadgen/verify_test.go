package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"slices"
	"strings"
	"testing"
)

func testEnv(t *testing.T) *env {
	t.Helper()
	fx := testFixture(t)
	users := make([]user, userCount)
	for i := range users {
		users[i] = user{id: userID(i), email: "bench" + pad3(i) + "@example.invalid", password: testPassword}
	}
	return &env{fx: fx, users: users, patches: newPatchPool(fx, 2), acks: newAckSample(1), tag: "test",
		meta: map[string]string{"rows:" + ownedCollection: "4000", "rows:" + relatedCollection: "1000", "rows:" + publicCollection: "10000"}}
}

func encodePage[T any](t *testing.T, items []T) []byte {
	t.Helper()
	raw, err := json.Marshal(listPage[T]{TotalItems: -1, Items: items})
	if err != nil {
		t.Fatal(err)
	}
	return raw
}

func TestExpandedCommentsNeedTheRightPostAndCategory(t *testing.T) {
	e := testEnv(t)
	build := func() []expandedComment {
		c := expandedComment{comment: e.fx.comment(3)}
		c.Expand.Post = &expandedPost{post: e.fx.post(3)}
		c.Expand.Post.Expand.Category = &category{recordID("g", e.fx.category(3)), tenantID(3), e.fx.categoryName(e.fx.category(3))}
		return []expandedComment{c}
	}
	if err := e.verifyComments(encodePage(t, build()), []int{3}, true); err != nil {
		t.Fatal(err)
	}
	for name, change := range map[string]func(c *expandedComment){
		"no expansion":   func(c *expandedComment) { c.Expand.Post = nil },
		"other post":     func(c *expandedComment) { c.Expand.Post.post = e.fx.post(103) },
		"no category":    func(c *expandedComment) { c.Expand.Post.Expand.Category = nil },
		"other category": func(c *expandedComment) { c.Expand.Post.Expand.Category.Name = "Category 9" },
		"other comment":  func(c *expandedComment) { c.comment = e.fx.comment(103) },
	} {
		items := build()
		change(&items[0])
		if e.verifyComments(encodePage(t, items), []int{3}, true) == nil {
			t.Errorf("%s accepted", name)
		}
	}
}

func TestStatisticsMustEqualTheFixtureTotals(t *testing.T) {
	e := testEnv(t)
	rows := make([]statsRow, 4)
	for c := range rows {
		total, sum := 0, int64(0)
		for i := range testPosts {
			if e.fx.category(i) == 5*4+c {
				total++
				sum += e.fx.n(i)
			}
		}
		rows[c] = statsRow{recordID("g", 20+c), tenantID(5), json.Number(fmt.Sprint(total)), json.Number(fmt.Sprint(sum))}
	}
	if err := e.verifyStats(encodePage(t, rows), 5); err != nil {
		t.Fatal(err)
	}
	if !errors.Is(e.verifyStats(encodePage(t, rows), 6), errForeignRecord) {
		t.Error("statistics of another tenant accepted")
	}
	rows[2].SumN = "1"
	if e.verifyStats(encodePage(t, rows), 5) == nil {
		t.Error("wrong sum accepted")
	}
}

func TestSearchResultsMustContainThePickedPost(t *testing.T) {
	e := testEnv(t)
	term := e.fx.hex(307)[termStart:termEnd]
	if err := e.verifySearch(encodePage(t, []post{e.fx.post(307)}), 7, 307, term); err != nil {
		t.Fatal(err)
	}
	for name, items := range map[string][]post{"empty": {}, "without the term": {e.fx.post(107), e.fx.post(307)}} {
		if e.verifySearch(encodePage(t, items), 7, 307, term) == nil {
			t.Errorf("%s accepted", name)
		}
	}
}

func TestOwnItemsBelongToTheUserUnderEachRule(t *testing.T) {
	e := testEnv(t)
	for u := range userCount {
		if own := e.ownItems(ownedCollection, u); len(own) != listSize || slices.ContainsFunc(own, func(i item) bool { return i.OwnerID != userID(u) }) {
			t.Fatalf("user %d: %+v", u, own)
		}
		for _, i := range e.ownItems(relatedCollection, u) {
			var k int
			if _, err := fmt.Sscanf(i.PostID, "p%x", &k); err != nil || e.fx.owner(k) != u {
				t.Fatalf("user %d sees %+v", u, i)
			}
		}
	}
	want := e.itemPage(publicCollection, 500)
	if len(want) != listSize || want[19].ID != recordID("l", 9999) {
		t.Fatalf("last page %+v", want)
	}
	if !errors.Is(verifyItems(encodePage(t, e.itemPage(publicCollection, 499)), want), errForeignRecord) {
		t.Error("records of another page accepted")
	}
}

func TestBatchResultsAreCheckedOneByOne(t *testing.T) {
	e := testEnv(t)
	want := []post{e.newPost(0, 0), e.newPost(1, 0)}
	build := func() []batchResult {
		results := []batchResult{{200, want[0]}, {200, want[1]}}
		results[0].Body.ID, results[1].Body.ID = "aaaaaaaaaaaaaaa", "bbbbbbbbbbbbbbb"
		return results
	}
	if err := verifyBatch(build(), want); err != nil {
		t.Fatal(err)
	}
	for name, change := range map[string]func(r []batchResult){
		"failed item": func(r []batchResult) { r[1].Status = 400 },
		"repeated id": func(r []batchResult) { r[1].Body.ID = r[0].Body.ID },
		"swapped":     func(r []batchResult) { r[0], r[1] = r[1], r[0] },
		"missing id":  func(r []batchResult) { r[0].Body.ID = "" },
	} {
		results := build()
		change(results)
		if verifyBatch(results, want) == nil {
			t.Errorf("%s accepted", name)
		}
	}
}

func TestPreparedCollectionsNeverTouchCanonicalOnes(t *testing.T) {
	known := []string{"bench_tenants", usersCollection, "bench_categories", postsCollection}
	prefixes := map[string]string{}
	for _, def := range collectionDefs() {
		if !strings.HasPrefix(def.name, "sh_") {
			t.Errorf("%s is not a sh_ collection", def.name)
		}
		for _, field := range def.fields {
			if target, ok := field["collectionId"].(string); ok && !slices.Contains(known, target) {
				t.Errorf("%s refers to %s before it exists", def.name, target)
			}
		}
		if prefix := itemPrefix(def.name); def.rows != nil {
			if prefix == "" || prefixes[prefix] != "" {
				t.Errorf("%s and %s share the id prefix %q", def.name, prefixes[prefix], prefix)
			}
			prefixes[prefix] = def.name
		}
		known = append(known, def.name)
	}
	for name, def := range scenarios {
		if missing := slices.ContainsFunc(def.collections, func(c string) bool { return !slices.Contains(known, c) }); missing || def.probe == nil || (def.op == nil) != def.realtime {
			t.Errorf("scenario %s is incomplete", name)
		}
	}
}

func TestCheckDistinguishesRefusalsFailuresAndUnsupported(t *testing.T) {
	c := &checker{e: testEnv(t)}
	for status, refused := range map[int]bool{200: false, 204: false, 500: false, 400: true, 401: true, 403: true, 404: true} {
		if got := c.refuse("write", reply{status: status}) == nil; got != refused {
			t.Errorf("status %d refused: %v", status, got)
		}
	}
	if c.refuse("write", reply{err: errors.New("x")}) == nil {
		t.Error("a transport error counts as a refusal")
	}
	if c.refuseList("list", reply{status: 200, body: []byte(`{"items":[{"id":"x"}],"totalItems":1}`)}) == nil {
		t.Error("visible records count as a refusal")
	}
	for want, err := range map[string]error{statusPass: nil, statusFail: errMismatch, statusUnsupported: fmt.Errorf("%w: reason", errUnsupported)} {
		def := scenarioDef{mutating: true, probe: func(context.Context, *checker) error { return err }}
		if got := c.scenario(context.Background(), def); got.Status != want {
			t.Errorf("%v is %s, want %s", err, got.Status, want)
		}
	}
}

func TestStrictRLSIsUnsupportedUnlessTheServerEnforcesIt(t *testing.T) {
	for body, want := range map[string]string{
		`{"strict":false,"applyStatus":"applied"}`: statusUnsupported,
		`{"strict":true,"applyStatus":"failed"}`:   statusFail,
		`{"strict":true,"applyStatus":"applied"}`:  statusPass,
	} {
		server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) { fmt.Fprint(w, body) }))
		c := &checker{e: testEnv(t), admin: admin{api: newClient(server.URL, 1e9, 1)}}
		if got := c.scenario(context.Background(), scenarioDef{mutating: true, probe: probeStrictRLS}); got.Status != want {
			t.Errorf("%s: %+v", body, got)
		}
		server.Close()
	}
}
