package main

import (
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"sync"
	"sync/atomic"
)

// singlePool hands out every index once: a record is never deleted twice.
type singlePool struct {
	next atomic.Int64
	size int64
}

func newSinglePool(size int) *singlePool { return &singlePool{size: int64(size)} }

func (p *singlePool) take() (int, bool) {
	k := p.next.Add(1) - 1
	return int(k), k < p.size
}

// lease is the exclusive right to patch a post to a generation.
type lease struct {
	post       int
	generation int
}

// patchPool leases the canonical posts in index order, so that consecutive leases
// belong to different users. A post has at most one patch in flight and is
// patched at most passes times. It also knows which titles a reader may see.
type patchPool struct {
	fx     *fixture
	salt   string
	passes int

	mu    sync.Mutex
	queue []int32 // free posts, a ring of capacity fx.posts
	head  int
	free  int

	issued []atomic.Int32 // the last generation sent
	done   []atomic.Int32 // the last generation acknowledged
}

func newPatchPool(fx *fixture, passes int) *patchPool {
	p := &patchPool{
		fx: fx, passes: passes, queue: make([]int32, fx.posts), free: fx.posts,
		issued: make([]atomic.Int32, fx.posts), done: make([]atomic.Int32, fx.posts),
	}
	for i := range p.queue {
		p.queue[i] = int32(i)
	}
	return p
}

func (p *patchPool) acquire() (lease, bool) {
	p.mu.Lock()
	defer p.mu.Unlock()
	if p.free == 0 {
		return lease{}, false
	}
	post := int(p.queue[p.head])
	p.head = (p.head + 1) % len(p.queue)
	p.free--
	return lease{post: post, generation: int(p.issued[post].Add(1))}, true
}

// release returns the post for its next pass. A post whose patch has no
// confirmed outcome is retired.
func (p *patchPool) release(l lease, confirmed bool) {
	if !confirmed {
		return
	}
	p.done[l.post].Store(int32(l.generation))
	if l.generation >= p.passes {
		return
	}
	p.mu.Lock()
	defer p.mu.Unlock()
	p.queue[(p.head+p.free)%len(p.queue)] = int32(l.post)
	p.free++
}

func (p *patchPool) acked(post int) int { return int(p.done[post].Load()) }

// title is the title that the patch of the generation writes (0 is the fixture title).
func (p *patchPool) title(post, generation int) string {
	if generation == 0 {
		return "Post " + p.fx.hex(post)[:27]
	}
	digest := sha256.Sum256(fmt.Appendf(nil, "%s:patch:%d:%d", p.salt, post, generation))
	return "Patch " + hex.EncodeToString(digest[:])[:26]
}

// matches reports whether got is the fixture post i with a title that could be
// visible to a request started when the generation ackedBefore was confirmed.
func (p *patchPool) matches(got post, i, ackedBefore int) bool {
	want := p.fx.post(i)
	for generation := ackedBefore; generation <= int(p.issued[i].Load()); generation++ {
		want.Title = p.title(i, generation)
		if got.equal(want) {
			return true
		}
	}
	return false
}
