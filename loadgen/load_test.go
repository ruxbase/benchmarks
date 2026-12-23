package main

import (
	"context"
	"sync/atomic"
	"testing"
	"time"
)

func TestCountModelSendsExactlyTheRequestedOperations(t *testing.T) {
	var calls atomic.Int64
	total, _ := runLoad(context.Background(), loadPlan{concurrency: 7, requests: 1000, seed: 1}, &errorLog{}, func(context.Context, *worker) outcome {
		calls.Add(1)
		return outcome{status: 200, latency: time.Millisecond}
	})
	if calls.Load() != 1000 || total.attempted() != 1000 || total.kinds[outcomeValid] != 1000 || total.latency.count != 1000 {
		t.Fatalf("calls %d attempted %d", calls.Load(), total.attempted())
	}
}

func TestDurationModelStopsAndBoundsConcurrency(t *testing.T) {
	var active, peak atomic.Int64
	start := time.Now()
	total, window := runLoad(context.Background(), loadPlan{concurrency: 4, duration: 50 * time.Millisecond, seed: 1}, &errorLog{}, func(context.Context, *worker) outcome {
		now := active.Add(1)
		for old := peak.Load(); now > old && !peak.CompareAndSwap(old, now); old = peak.Load() {
		}
		time.Sleep(time.Millisecond)
		active.Add(-1)
		return outcome{status: 200}
	})
	if peak.Load() > 4 || total.attempted() == 0 || time.Since(start) > 5*time.Second {
		t.Fatalf("peak %d attempted %d", peak.Load(), total.attempted())
	}
	if window.ended.Sub(window.started) < 50*time.Millisecond {
		t.Fatal("window shorter than the duration")
	}
}

func TestExhaustedPoolStopsTheTrialAndIsReported(t *testing.T) {
	pool := newSinglePool(10)
	total, window := runLoad(context.Background(), loadPlan{concurrency: 3, requests: 100, seed: 1}, &errorLog{}, func(context.Context, *worker) outcome {
		if _, ok := pool.take(); !ok {
			return outcome{kind: outcomeExhausted}
		}
		return outcome{status: 204}
	})
	r := buildResult(spec{Model: "count", Requests: 100}, total, window, nil)
	if !r.CapacityExhausted || r.Attempted != 10 || r.ValidOps != 10 || r.Dropped != 90 {
		t.Fatalf("%+v", r)
	}
}

func TestWorkersAreSeededDeterministically(t *testing.T) {
	draw := func(seed uint64) [4]int64 {
		var values [4]int64
		runLoad(context.Background(), loadPlan{concurrency: 4, requests: 4, seed: seed}, &errorLog{}, func(_ context.Context, w *worker) outcome {
			time.Sleep(5 * time.Millisecond)
			values[w.id] = w.rng.Int64()
			return outcome{}
		})
		return values
	}
	first := newWorker(9, 0).rng.Int64()
	if first != newWorker(9, 0).rng.Int64() || first == newWorker(9, 1).rng.Int64() || first == newWorker(10, 0).rng.Int64() {
		t.Fatal("worker streams are not deterministic and distinct")
	}
	if draw(9)[0] != 0 && draw(9)[0] != first {
		t.Fatal("run does not use the seeded worker stream")
	}
}
