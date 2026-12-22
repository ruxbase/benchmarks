package main

import (
	"math"
	"math/rand/v2"
	"slices"
	"testing"
)

func TestBucketIndexIsExactBelow64(t *testing.T) {
	for v := int64(0); v < 64; v++ {
		if bucketIndex(v) != int(v) || bucketUpper(int(v)) != v {
			t.Fatalf("value %d: index %d upper %d", v, bucketIndex(v), bucketUpper(bucketIndex(v)))
		}
	}
}

func TestBucketsAreContiguousAndWithinRelativeError(t *testing.T) {
	for index := 1; index < 2000; index++ {
		lower := bucketUpper(index-1) + 1
		upper := bucketUpper(index)
		if bucketIndex(lower) != index || bucketIndex(upper) != index {
			t.Fatalf("bucket %d [%d,%d] does not contain its bounds", index, lower, upper)
		}
		if relative := float64(upper-lower) / float64(lower); relative > 0.016 {
			t.Fatalf("bucket %d relative error %f", index, relative)
		}
	}
}

func TestPercentilesMatchSortedValuesWithinBucketError(t *testing.T) {
	random := rand.New(rand.NewPCG(1, 2))
	values := make([]int64, 20000)
	h := &histogram{}
	for i := range values {
		values[i] = int64(math.Exp(random.Float64() * 14))
		h.record(values[i])
	}
	slices.Sort(values)
	for _, p := range []float64{50, 90, 95, 99, 99.9} {
		exact := values[int(math.Ceil(p/100*float64(len(values))))-1]
		got := h.percentile(p)
		if got < exact || float64(got-exact) > 0.016*float64(exact)+1 {
			t.Errorf("p%v = %d, exact %d", p, got, exact)
		}
	}
}

func TestMergeEqualsRecordingEverythingInOneHistogram(t *testing.T) {
	a, b, whole := &histogram{}, &histogram{}, &histogram{}
	for v := int64(0); v < 5000; v += 7 {
		whole.record(v)
		if v%2 == 0 {
			a.record(v)
		} else {
			b.record(v)
		}
	}
	a.merge(b)
	if !slices.Equal(a.counts, whole.counts) || a.summary() == (latencySummary{}) || a.count != whole.count || a.sum != whole.sum {
		t.Fatal("merged histogram differs")
	}
}

func TestEmptySummaryIsNullAndP999NeedsTenThousandSamples(t *testing.T) {
	h := &histogram{}
	if s := h.summary(); s.Count != 0 || s.Min != nil || s.P50 != nil || s.P999 != nil {
		t.Fatalf("empty summary has values: %+v", s)
	}
	for range 9999 {
		h.record(100)
	}
	if h.summary().P999 != nil {
		t.Fatal("p999 reported below 10000 samples")
	}
	h.record(100)
	if h.summary().P999 == nil {
		t.Fatal("p999 missing at 10000 samples")
	}
}
