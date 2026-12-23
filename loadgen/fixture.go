package main

import (
	"cmp"
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"fmt"
	"slices"
	"strconv"
	"strings"
)

// post is a bench_posts row. The pointers tell a missing value from a zero one.
type post struct {
	ID         string `json:"id"`
	TenantID   string `json:"tenant_id"`
	AuthorID   string `json:"author_id"`
	CategoryID string `json:"category_id"`
	Title      string `json:"title"`
	Body       string `json:"body"`
	N          *int64 `json:"n"`
	Published  *bool  `json:"published"`
}

func (p post) equal(want post) bool {
	return p.ID == want.ID && p.TenantID == want.TenantID && p.AuthorID == want.AuthorID &&
		p.CategoryID == want.CategoryID && p.Title == want.Title && p.Body == want.Body &&
		p.N != nil && *p.N == *want.N && p.Published != nil && *p.Published == *want.Published
}

type comment struct {
	ID       string `json:"id"`
	TenantID string `json:"tenant_id"`
	PostID   string `json:"post_id"`
	AuthorID string `json:"author_id"`
	Body     string `json:"body"`
}

// fixture recomputes the rows of dataset.py.
type fixture struct {
	seed    uint64
	posts   int
	digests [][sha256.Size]byte
	byN     [][]int32 // post indexes of each tenant ordered by n, id
}

func newFixture(seed uint64, posts int) *fixture {
	fx := &fixture{seed: seed, posts: posts, digests: make([][sha256.Size]byte, posts), byN: make([][]int32, tenantCount)}
	for i := range posts {
		fx.digests[i] = fixtureDigest(seed, strconv.Itoa(i))
		fx.byN[i%tenantCount] = append(fx.byN[i%tenantCount], int32(i))
	}
	for _, order := range fx.byN {
		slices.SortFunc(order, func(a, b int32) int {
			return cmp.Or(cmp.Compare(fx.n(int(a)), fx.n(int(b))), cmp.Compare(a, b))
		})
	}
	return fx
}

func fixtureDigest(seed uint64, key string) [sha256.Size]byte {
	return sha256.Sum256([]byte(strconv.FormatUint(seed, 10) + ":" + key))
}

func recordID(prefix string, index int) string { return fmt.Sprintf("%s%014x", prefix, index) }
func tenantID(tenant int) string               { return recordID("t", tenant) }
func userID(user int) string                   { return recordID("u", user) }
func postID(i int) string                      { return recordID("p", i) }
func userTenant(user int) int                  { return user / 2 }

func (fx *fixture) n(i int) int64 {
	return int64(binary.BigEndian.Uint32(fx.digests[i][:4]) % 1_000_000)
}
func (fx *fixture) published(i int) bool    { return fx.digests[i][4] < 192 }
func (fx *fixture) hex(i int) string        { return hex.EncodeToString(fx.digests[i][:]) }
func (fx *fixture) owner(i int) int         { return i%tenantCount*2 + i/tenantCount%2 }
func (fx *fixture) category(i int) int      { return i%tenantCount*4 + i/tenantCount%4 }
func (fx *fixture) perTenant() int          { return fx.posts / tenantCount }
func (fx *fixture) tenantPost(t, b int) int { return b*tenantCount + t }

func (fx *fixture) post(i int) post {
	digest, n, published := fx.hex(i), fx.n(i), fx.published(i)
	return post{
		ID: postID(i), TenantID: tenantID(i % tenantCount), AuthorID: userID(fx.owner(i)),
		CategoryID: recordID("g", fx.category(i)), Title: "Post " + digest[:27],
		Body: strings.Repeat(digest, 4), N: &n, Published: &published,
	}
}

func (fx *fixture) comment(i int) comment {
	return comment{
		ID: recordID("c", i), TenantID: tenantID(i % tenantCount), PostID: postID(i),
		AuthorID: userID(i%tenantCount*2 + 1 - i/tenantCount%2), Body: strings.Repeat(fx.hex(i), 2),
	}
}

func (fx *fixture) categoryName(c int) string { return "Category " + strconv.Itoa(c%4) }

// item is a row of the simple sh_* collections. A collection without one of the
// fields leaves it empty.
type item struct {
	ID      string `json:"id"`
	OwnerID string `json:"owner_id"`
	PostID  string `json:"post_id"`
	Title   string `json:"title"`
	Stamp   string `json:"stamp"`
}

// item returns the deterministic row k of a seeded sh_* collection.
func (fx *fixture) item(prefix string, k int) item {
	digest := fixtureDigest(fx.seed, prefix+":"+strconv.Itoa(k))
	return item{ID: recordID(prefix, k), OwnerID: userID(k % userCount), Title: "Item " + hex.EncodeToString(digest[:])[:27]}
}
