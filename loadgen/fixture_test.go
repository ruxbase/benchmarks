package main

import (
	"slices"
	"testing"
)

const testPosts = 1000

func testFixture(t testing.TB) *fixture {
	t.Helper()
	return newFixture(42, testPosts)
}

// Expected values printed by dataset.py: rows("posts", 1000, 42) and rows("comments", 1000, 42).
func TestFixtureMatchesDatasetPy(t *testing.T) {
	fx := testFixture(t)
	post := fx.post(735)
	if post.ID != "p000000000002df" || post.TenantID != "t00000000000023" || post.AuthorID != "u00000000000047" ||
		post.CategoryID != "g0000000000008f" || post.Title != "Post "+pyDigest735[:27] ||
		post.Body != pyDigest735+pyDigest735+pyDigest735+pyDigest735 || *post.N != pyN735 || *post.Published != pyPublished735 {
		t.Fatalf("post 735 differs from dataset.py: %+v", post)
	}
	comment := fx.comment(735)
	if comment.ID != "c000000000002df" || comment.PostID != post.ID || comment.AuthorID != "u00000000000046" ||
		comment.TenantID != post.TenantID || comment.Body != pyDigest735+pyDigest735 {
		t.Fatalf("comment 735 differs from dataset.py: %+v", comment)
	}
}

func TestPostOwnersCoverAllUsersEqually(t *testing.T) {
	fx := testFixture(t)
	owned := map[int]int{}
	for i := range testPosts {
		owned[fx.owner(i)]++
	}
	if len(owned) != userCount {
		t.Fatalf("%d owners", len(owned))
	}
	for user, n := range owned {
		if n != testPosts/userCount {
			t.Fatalf("user %d owns %d", user, n)
		}
	}
}

func TestTenantOrderIsByNThenID(t *testing.T) {
	fx := testFixture(t)
	order := fx.byN[7]
	if len(order) != testPosts/tenantCount || !slices.IsSortedFunc(order, func(a, b int32) int {
		if fx.n(int(a)) != fx.n(int(b)) {
			return int(fx.n(int(a)) - fx.n(int(b)))
		}
		return int(a - b)
	}) {
		t.Fatal("tenant posts are not ordered by n, id")
	}
	for _, i := range order {
		if i%tenantCount != 7 {
			t.Fatalf("post %d is not of tenant 7", i)
		}
	}
}

func TestVerifyPostRejectsEveryWrongField(t *testing.T) {
	fx := testFixture(t)
	want := fx.post(5)
	if !want.equal(fx.post(5)) {
		t.Fatal("identical posts differ")
	}
	zero, no := int64(0), !*want.Published
	for name, change := range map[string]func(*post){
		"id": func(p *post) { p.ID = "x" }, "tenant": func(p *post) { p.TenantID = "x" },
		"author": func(p *post) { p.AuthorID = "x" }, "category": func(p *post) { p.CategoryID = "x" },
		"title": func(p *post) { p.Title = "x" }, "body": func(p *post) { p.Body = "x" },
		"n": func(p *post) { p.N = &zero }, "missing n": func(p *post) { p.N = nil },
		"published": func(p *post) { p.Published = &no }, "missing published": func(p *post) { p.Published = nil },
	} {
		got := fx.post(5)
		change(&got)
		if got.equal(want) {
			t.Errorf("wrong %s accepted", name)
		}
	}
}

const (
	pyDigest735    = "7a806b7dd61f4a4de7426cdf8b8c6ea1e945a644cf1dd70de7052f6b73486160"
	pyN735         = 236477
	pyPublished735 = false
)
