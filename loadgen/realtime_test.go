package main

import (
	"bufio"
	"net/http/httptest"
	"strings"
	"testing"
)

func realtimeSpec(t *testing.T, server *httptest.Server, scenario string) spec {
	t.Helper()
	s := testSpec(t, server, scenario)
	s.Model, s.Requests, s.DurationMS = "duration", 0, 1000
	s.TimeoutMS = 1000
	s.Options = options{Clients: 5, Rate: 40, Events: 30}
	return s
}

func TestRealtimeCountsOnlyDeliveredEvents(t *testing.T) {
	_, server := newFakeServer(t)
	output, stderr, _ := runCommand(t, "run", realtimeSpec(t, server, "realtime"))
	if stderr != "" {
		t.Fatal(stderr)
	}
	rt := output["realtime"].(map[string]any)
	if number(t, rt, "clients") != 5 || number(t, rt, "connected") != 5 || number(t, rt, "events") != 30 || number(t, rt, "expected") != 150 ||
		number(t, rt, "delivered") != 150 || number(t, rt, "missing") != 0 || number(t, rt, "duplicates") != 0 || number(t, rt, "unexpected") != 0 {
		t.Fatalf("%v", rt)
	}
	if number(t, output, "valid_ops") != 150 || output["latency"].(map[string]any)["count"].(float64) != 150 {
		t.Fatalf("%v", output)
	}
	if output["throughput_kind"] != "offered_bound" {
		t.Fatal("realtime throughput is not marked as bound by the offered rate")
	}
	if rt["subscribe_latency"].(map[string]any)["count"].(float64) != 5 {
		t.Fatal("subscription latency is not reported for each client")
	}
}

func TestLateDuplicatesAreDetected(t *testing.T) {
	f, server := newFakeServer(t)
	f.echo = 1
	output, stderr, _ := runCommand(t, "run", realtimeSpec(t, server, "realtime"))
	if stderr != "" {
		t.Fatal(stderr)
	}
	rt := output["realtime"].(map[string]any)
	if number(t, rt, "duplicates") != 150 || number(t, rt, "delivered") != 150 {
		t.Fatalf("%v", rt)
	}
	if elapsed := number(t, output, "elapsed_ns"); elapsed > int(duplicateGrace)+800e6 {
		t.Fatalf("the grace period is part of the window: %d ns", elapsed)
	}
}

func TestWarmupSignsInTheSubscribers(t *testing.T) {
	f, server := newFakeServer(t)
	s := realtimeSpec(t, server, "realtime")
	s.WarmupMS = 20
	if _, stderr, code := runCommand(t, "warmup", s); code != 0 {
		t.Fatal(stderr)
	}
	want := userCount + s.Options.Clients
	s.WarmupMS = 0
	if _, stderr, code := runCommand(t, "run", s); code != 0 {
		t.Fatal(stderr)
	}
	if f.logins != want {
		t.Fatalf("%d logins, want %d", f.logins, want)
	}
}

func TestReconnectingClientsReportTheEventsTheyMissed(t *testing.T) {
	_, server := newFakeServer(t) // without replay
	output, stderr, _ := runCommand(t, "run", realtimeSpec(t, server, "realtime_reconnect"))
	if stderr != "" {
		t.Fatal(stderr)
	}
	rt := output["realtime"].(map[string]any)
	if number(t, rt, "reconnects") != 5 || number(t, rt, "missing") == 0 {
		t.Fatalf("%v", rt)
	}
	if number(t, output, "timeouts") != number(t, rt, "missing") || number(t, output, "valid_ops") != number(t, rt, "delivered") {
		t.Fatalf("%v", output)
	}
}

func TestReplayedEventsAreRecoveredOnce(t *testing.T) {
	f, server := newFakeServer(t)
	f.replay = true
	output, stderr, _ := runCommand(t, "run", realtimeSpec(t, server, "realtime_reconnect"))
	if stderr != "" {
		t.Fatal(stderr)
	}
	rt := output["realtime"].(map[string]any)
	if number(t, rt, "reconnects") != 5 || number(t, rt, "missing") != 0 || number(t, rt, "recovered") == 0 || number(t, rt, "delivered") != 150 {
		t.Fatalf("%v", rt)
	}
}

func TestReadFrame(t *testing.T) {
	reader := bufio.NewReader(strings.NewReader(":comment\n\nid:7\nevent:a/*\ndata:{\"x\":1}\n\nid: 8\r\nevent: b\r\ndata: 2\r\n\r\n"))
	for _, want := range []frame{{"7", "a/*", `{"x":1}`}, {"8", "b", "2"}} {
		if got, err := readFrame(reader); err != nil || got != want {
			t.Fatalf("%+v %v", got, err)
		}
	}
	if _, err := readFrame(reader); err == nil {
		t.Fatal("end of stream is not an error")
	}
}
