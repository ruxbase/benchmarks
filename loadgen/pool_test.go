package main

import (
	"sync"
	"testing"
)

func TestSinglePoolNeverHandsOutARecordTwice(t *testing.T) {
	const size, workers = 5000, 32
	pool := newSinglePool(size)
	var mu sync.Mutex
	seen := map[int]bool{}
	var wg sync.WaitGroup
	for range workers {
		wg.Go(func() {
			for {
				k, ok := pool.take()
				if !ok {
					return
				}
				mu.Lock()
				if seen[k] {
					t.Errorf("record %d allocated twice", k)
				}
				seen[k] = true
				mu.Unlock()
			}
		})
	}
	wg.Wait()
	if len(seen) != size {
		t.Fatalf("allocated %d of %d", len(seen), size)
	}
	if _, ok := pool.take(); ok {
		t.Fatal("exhausted pool handed out a record")
	}
}

func TestPatchPoolLeasesExclusivelyUntilAllPassesAreUsed(t *testing.T) {
	fx := testFixture(t)
	pool := newPatchPool(fx, 2)
	leased := map[int]int{}
	users := map[int]bool{}
	for pass := 1; pass <= 2; pass++ {
		var leases []lease
		for range testPosts {
			l, ok := pool.acquire()
			if !ok {
				t.Fatal("pool ended early")
			}
			if l.generation != pass {
				t.Fatalf("post %d generation %d in pass %d", l.post, l.generation, pass)
			}
			leased[l.post]++
			users[fx.owner(l.post)] = true
			leases = append(leases, l)
		}
		if _, ok := pool.acquire(); ok {
			t.Fatal("a record in flight was leased again")
		}
		for _, l := range leases {
			pool.release(l, true)
		}
	}
	if _, ok := pool.acquire(); ok {
		t.Fatal("exhausted pool handed out a record")
	}
	if len(leased) != testPosts || len(users) != userCount {
		t.Fatalf("covered %d posts of %d users", len(leased), len(users))
	}
}

func TestPatchPoolRetiresRecordsWithAnUnknownOutcome(t *testing.T) {
	pool := newPatchPool(testFixture(t), 5)
	first, _ := pool.acquire()
	pool.release(first, false)
	for {
		l, ok := pool.acquire()
		if !ok {
			return
		}
		if l.post == first.post {
			t.Fatal("record with an unknown outcome was patched again")
		}
		pool.release(l, l.generation < 5)
	}
}

func TestLedgerAcceptsOnlyGenerationsThatCouldBeVisible(t *testing.T) {
	fx := testFixture(t)
	pool := newPatchPool(fx, 3)
	original := fx.post(0)
	before := pool.acked(0)
	l, _ := pool.acquire() // post 0
	patched := fx.post(0)
	patched.Title = pool.title(0, 1)
	if !pool.matches(original, 0, before) || !pool.matches(patched, 0, before) {
		t.Fatal("both titles are possible while the patch is in flight")
	}
	pool.release(l, true)
	after := pool.acked(0)
	if pool.matches(original, 0, after) {
		t.Fatal("stale title accepted after the acknowledged patch")
	}
	if !pool.matches(patched, 0, after) {
		t.Fatal("patched title rejected")
	}
	future := fx.post(0)
	future.Title = pool.title(0, 2)
	if pool.matches(future, 0, after) {
		t.Fatal("title that was never written accepted")
	}
}
