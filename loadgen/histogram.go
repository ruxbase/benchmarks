package main

import (
	"math"
	"math/bits"
)

// loghist-v1: microsecond values below 64 are exact; above, every power of two
// has 64 linear sub-buckets.
const (
	histogramScheme  = "loghist-v1"
	histogramSubBits = 6
	histogramSub     = 1 << histogramSubBits
	minP999Samples   = 10000
)

type histogram struct {
	counts   []uint64
	count    uint64
	sum      int64
	min, max int64
}

func bucketIndex(v int64) int {
	if v < histogramSub {
		return int(max(v, 0))
	}
	shift := bits.Len64(uint64(v)) - 1 - histogramSubBits
	return histogramSub*(shift+1) + int(v>>shift) - histogramSub
}

// bucketUpper returns the largest value of the bucket.
func bucketUpper(index int) int64 {
	if index < histogramSub {
		return int64(index)
	}
	shift := index/histogramSub - 1
	return int64(histogramSub+index%histogramSub+1)<<shift - 1
}

func (h *histogram) record(us int64) {
	us = max(us, 0)
	index := bucketIndex(us)
	if index >= len(h.counts) {
		h.counts = append(h.counts, make([]uint64, index+1-len(h.counts))...)
	}
	h.counts[index]++
	if h.count == 0 || us < h.min {
		h.min = us
	}
	h.max = max(h.max, us)
	h.count++
	h.sum += us
}

func (h *histogram) merge(other *histogram) {
	if other.count == 0 {
		return
	}
	if len(other.counts) > len(h.counts) {
		h.counts = append(h.counts, make([]uint64, len(other.counts)-len(h.counts))...)
	}
	for i, n := range other.counts {
		h.counts[i] += n
	}
	if h.count == 0 || other.min < h.min {
		h.min = other.min
	}
	h.max = max(h.max, other.max)
	h.count += other.count
	h.sum += other.sum
}

// percentile returns the upper bound of the bucket with the nearest-rank sample.
func (h *histogram) percentile(p float64) int64 {
	rank := max(uint64(math.Ceil(p/100*float64(h.count))), 1)
	var seen uint64
	for index, n := range h.counts {
		seen += n
		if seen >= rank {
			return bucketUpper(index)
		}
	}
	return h.max
}

// latencySummary holds microseconds; every value is null without samples.
type latencySummary struct {
	Count uint64 `json:"count"`
	Min   *int64 `json:"min_us"`
	Max   *int64 `json:"max_us"`
	Mean  *int64 `json:"mean_us"`
	P50   *int64 `json:"p50_us"`
	P90   *int64 `json:"p90_us"`
	P95   *int64 `json:"p95_us"`
	P99   *int64 `json:"p99_us"`
	P999  *int64 `json:"p999_us"`
}

func (h *histogram) summary() latencySummary {
	if h.count == 0 {
		return latencySummary{}
	}
	value := func(v int64) *int64 { return &v }
	s := latencySummary{
		Count: h.count, Min: value(h.min), Max: value(h.max), Mean: value(h.sum / int64(h.count)),
		P50: value(h.percentile(50)), P90: value(h.percentile(90)),
		P95: value(h.percentile(95)), P99: value(h.percentile(99)),
	}
	if h.count >= minP999Samples {
		s.P999 = value(h.percentile(99.9))
	}
	return s
}

type histogramExport struct {
	Scheme  string      `json:"scheme"`
	SubBits int         `json:"sub_bits"`
	Buckets [][2]uint64 `json:"buckets"` // [bucket index, count], non-empty buckets only
}

func (h *histogram) export() histogramExport {
	out := histogramExport{Scheme: histogramScheme, SubBits: histogramSubBits, Buckets: [][2]uint64{}}
	for index, n := range h.counts {
		if n > 0 {
			out.Buckets = append(out.Buckets, [2]uint64{uint64(index), n})
		}
	}
	return out
}
