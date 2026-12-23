package main

import (
	"bytes"
	"context"
	"encoding/json"
	"maps"
	"os"
	"slices"
	"strings"
	"testing"
)

func TestListEqualsTheConfiguredScenarios(t *testing.T) {
	raw, err := os.ReadFile("../configs/single-host.json")
	if err != nil {
		t.Skip("configs/single-host.json is outside of the build context")
	}
	var config struct {
		Scenarios map[string]struct {
			Mutating bool     `json:"mutating"`
			Models   []string `json:"models"`
		} `json:"scenarios"`
	}
	if err := json.Unmarshal(raw, &config); err != nil {
		t.Fatal(err)
	}
	var stdout bytes.Buffer
	if code := execute(context.Background(), []string{"list"}, nil, &stdout, os.Stderr); code != 0 {
		t.Fatal("list failed")
	}
	var listed []string
	if err := json.Unmarshal(stdout.Bytes(), &listed); err != nil {
		t.Fatal(err)
	}
	if want := slices.Sorted(maps.Keys(config.Scenarios)); !slices.Equal(listed, want) {
		t.Fatalf("listed %v\nwant %v", listed, want)
	}
	for name, configured := range config.Scenarios {
		if scenarios[name].mutating != configured.Mutating || scenarios[name].realtime == slices.Contains(configured.Models, "count") {
			t.Errorf("%s differs from its configuration", name)
		}
	}
}

func number(t *testing.T, output map[string]any, key string) int {
	t.Helper()
	value, ok := output[key].(float64)
	if !ok {
		t.Fatalf("%s is missing: %v", key, output)
	}
	return int(value)
}

func TestRunReportsTheContractFields(t *testing.T) {
	_, server := newFakeServer(t)
	output, stderr, code := runCommand(t, "run", testSpec(t, server, "read_one"))
	if code != 0 {
		t.Fatal(stderr)
	}
	want := []string{"attempted", "capacity_exhausted", "completed", "concurrency", "dropped", "elapsed_ns", "ended_unix_ms", "error_samples",
		"generator", "histogram", "http_errors", "incorrect_bodies", "latency", "model", "scenario", "schema", "semantic_failures",
		"started_unix_ms", "status_counts", "successful", "timeouts", "transport_errors", "trial_id", "unexpected_authz", "valid_ops"}
	if got := slices.Sorted(maps.Keys(output)); !slices.Equal(got, want) {
		t.Fatalf("fields %v", got)
	}
	if number(t, output, "attempted") != 40 || number(t, output, "valid_ops") != 40 || number(t, output, "successful") != 40 {
		t.Fatalf("%v", output)
	}
	latency := output["latency"].(map[string]any)
	if _, ok := latency["p999_us"]; !ok || latency["p999_us"] != nil || latency["count"].(float64) != 40 {
		t.Fatalf("%v", latency)
	}
	histogram := output["histogram"].(map[string]any)
	samples := 0.0
	for _, bucket := range histogram["buckets"].([]any) {
		samples += bucket.([]any)[1].(float64)
	}
	if histogram["scheme"] != "loghist-v1" || histogram["sub_bits"].(float64) != 6 || samples != 40 {
		t.Fatalf("%v", histogram)
	}
}

func TestStatus200WithAWrongBodyIsNeverASuccess(t *testing.T) {
	corruptions := map[string]func(value map[string]any){
		"wrong title":   func(v map[string]any) { v["title"] = "Post x" },
		"missing field": func(v map[string]any) { delete(v, "published") },
		"wrong type":    func(v map[string]any) { v["n"] = "12" },
		"empty object":  func(v map[string]any) { clear(v) },
	}
	for name, change := range corruptions {
		t.Run(name, func(t *testing.T) {
			f, server := newFakeServer(t)
			f.corrupt = func(path string, v map[string]any) {
				if strings.Contains(path, "/bench_posts/") {
					change(v)
				}
			}
			for _, scenario := range []string{"read_one", "random_read", "patch"} {
				output, stderr, _ := runCommand(t, "run", testSpec(t, server, scenario))
				if stderr != "" || number(t, output, "valid_ops") != 0 || number(t, output, "incorrect_bodies") != 40 || number(t, output, "completed") != 40 {
					t.Fatalf("%s: %v %s", scenario, output, stderr)
				}
				if output["latency"].(map[string]any)["p50_us"] != nil {
					t.Fatal("latency reported without a valid operation")
				}
				if samples := output["error_samples"].([]any); len(samples) == 0 || len(samples) > 5 {
					t.Fatalf("error samples %v", samples)
				}
			}
		})
	}
}

func TestListRejectsWrongPages(t *testing.T) {
	items := func(v map[string]any) []any { list, _ := v["items"].([]any); return list }
	for name, test := range map[string]struct {
		change func(v map[string]any)
		field  string
	}{
		"missing row":   {func(v map[string]any) { v["items"] = items(v)[1:] }, "incorrect_bodies"},
		"wrong order":   {func(v map[string]any) { slices.Reverse(items(v)) }, "incorrect_bodies"},
		"no items":      {func(v map[string]any) { v["items"] = []any{} }, "incorrect_bodies"},
		"wrong total":   {func(v map[string]any) { v["totalItems"] = 3 }, "incorrect_bodies"},
		"other tenant":  {func(v map[string]any) { items(v)[2].(map[string]any)["tenant_id"] = "tffffffffffffff" }, "unexpected_authz"},
		"changed title": {func(v map[string]any) { items(v)[9].(map[string]any)["title"] = "x" }, "incorrect_bodies"},
	} {
		t.Run(name, func(t *testing.T) {
			f, server := newFakeServer(t)
			f.corrupt = func(path string, v map[string]any) {
				if strings.HasSuffix(path, "/bench_posts/records") {
					test.change(v)
				}
			}
			output, stderr, _ := runCommand(t, "run", testSpec(t, server, "list_total"))
			if stderr != "" || number(t, output, "valid_ops") != 0 || number(t, output, test.field) != 40 {
				t.Fatalf("%v %s", output, stderr)
			}
		})
	}
}

func TestStatusCodesAreClassified(t *testing.T) {
	for status, field := range map[int]string{500: "http_errors", 429: "http_errors", 403: "unexpected_authz", 404: "unexpected_authz", 401: "unexpected_authz"} {
		f, server := newFakeServer(t)
		f.status = status
		o := evaluate("GET", newClient(server.URL, 1e9, 1).do(context.Background(), request{method: "GET", path: "/"}), 200, func([]byte) error { return nil })
		total := &tally{}
		total.add(o)
		raw, _ := json.Marshal(buildResult(spec{}, total, timing{}, nil))
		var output map[string]any
		_ = json.Unmarshal(raw, &output)
		if number(t, output, field) != 1 || number(t, output, "valid_ops") != 0 || output["status_counts"].(map[string]any)[pad3(status)] != 1.0 {
			t.Errorf("status %d: %s", status, raw)
		}
	}
}

func TestMixedReadsAcceptOwnPatchesAndReadThemBack(t *testing.T) {
	f, server := newFakeServer(t)
	s := testSpec(t, server, "mixed_80_20")
	s.Requests, s.Concurrency = 2000, 16
	output, stderr, _ := runCommand(t, "run", s)
	if stderr != "" || number(t, output, "valid_ops") != 2000 || number(t, output, "semantic_failures") != 0 {
		t.Fatalf("%v %s", output, stderr)
	}
	if len(f.patched) == 0 || len(f.created) == 0 {
		t.Fatal("no writes were sent")
	}
}

func TestLostWritesAreSemanticFailures(t *testing.T) {
	f, server := newFakeServer(t)
	f.corrupt = func(path string, v map[string]any) {
		if strings.Contains(path, "/sh_posts/records/") {
			v["title"] = "lost"
		}
	}
	output, stderr, _ := runCommand(t, "run", testSpec(t, server, "create"))
	if stderr != "" || number(t, output, "valid_ops") != 40 || number(t, output, "semantic_failures") != 40 {
		t.Fatalf("%v %s", output, stderr)
	}
}

func TestDeletesAreUniqueAndReportCapacity(t *testing.T) {
	f, server := newFakeServer(t)
	output, stderr, _ := runCommand(t, "run", testSpec(t, server, "delete"))
	if stderr != "" || output["capacity_exhausted"] != true || number(t, output, "valid_ops") != 7 || number(t, output, "dropped") != 33 {
		t.Fatalf("%v %s", output, stderr)
	}
	for id, n := range f.deleted {
		if n != 1 {
			t.Errorf("record %s was deleted %d times", id, n)
		}
	}
	if len(f.deleted) != 7 {
		t.Fatalf("%d records deleted", len(f.deleted))
	}
}

func TestTokensAreReusedByTheNextTrial(t *testing.T) {
	f, server := newFakeServer(t)
	s := testSpec(t, server, "read_one")
	for range 2 {
		if _, stderr, code := runCommand(t, "run", s); code != 0 {
			t.Fatal(stderr)
		}
	}
	if f.logins != userCount {
		t.Fatalf("%d logins for %d users", f.logins, userCount)
	}
}

// A run after its warm-up sends nothing but its own operations: no sign-in and no
// token probe can reach the resource counters of the measured window.
func TestWarmupFillsTheTokenCacheSoThatRunSendsOnlyItsOperations(t *testing.T) {
	f, server := newFakeServer(t)
	s := testSpec(t, server, "patch")
	s.WarmupMS = 30
	output, stderr, code := runCommand(t, "warmup", s)
	if code != 0 || number(t, output, "valid_ops") == 0 || len(output["error_samples"].([]any)) != 0 || output["trial_id"] != s.TrialID {
		t.Fatalf("%v %s", output, stderr)
	}
	if f.logins != userCount || len(f.patched) != 0 {
		t.Fatalf("%d logins, %d patched records", f.logins, len(f.patched))
	}
	s.WarmupMS = 0
	f.requests = 0
	if output, stderr, code = runCommand(t, "run", s); code != 0 {
		t.Fatal(stderr)
	}
	const metaRead = 1
	if want := number(t, output, "attempted") + number(t, output, "post_window_checks") + metaRead; f.requests != want || f.logins != userCount {
		t.Fatalf("%d requests, want %d; %d logins", f.requests, want, f.logins)
	}
}

func TestWarmupReportsItsErrors(t *testing.T) {
	f, server := newFakeServer(t)
	f.corrupt = func(path string, v map[string]any) {
		if strings.Contains(path, "/bench_posts/") {
			v["title"] = "wrong"
		}
	}
	s := testSpec(t, server, "read_one")
	s.WarmupMS = 20
	output, stderr, code := runCommand(t, "warmup", s)
	if code != 0 || number(t, output, "incorrect_bodies") == 0 || len(output["error_samples"].([]any)) == 0 {
		t.Fatalf("%v %s", output, stderr)
	}
}

func TestInvalidSpecsAreRejected(t *testing.T) {
	_, server := newFakeServer(t)
	for name, change := range map[string]func(s *spec){
		"unknown scenario":  func(s *spec) { s.Scenario = "nope" },
		"admin credentials": func(s *spec) { s.Options.AdminPassword = "x" },
		"concurrency":       func(s *spec) { s.Concurrency = 1001 },
		"model":             func(s *spec) { s.Model = "rate" },
		"mixed models":      func(s *spec) { s.DurationMS = 5 },
		"post count":        func(s *spec) { s.PostCount = 1050 },
		"clients":           func(s *spec) { s.Options.Clients = 1001 },
		"rate":              func(s *spec) { s.Options.Rate = 1001 },
		"events":            func(s *spec) { s.Options.Events = -1 },
		"pool":              func(s *spec) { s.Options.DeletePool = 1_000_001 },
		"patch passes":      func(s *spec) { s.Options.PatchPasses = -1 },
		"batch size":        func(s *spec) { s.Options.BatchSize = 51 },
		"timeout":           func(s *spec) { s.TimeoutMS = -1 },
		"fixture seed":      func(s *spec) { s.FixtureSeed = 1 << 32 },
		"schema":            func(s *spec) { s.Schema = 2 },
		"warm-up":           func(s *spec) { s.WarmupMS = -1 },
		"warm-up in run":    func(s *spec) { s.WarmupMS = 100 },
		"no trial id":       func(s *spec) { s.TrialID = "" },
		"no users":          func(s *spec) { s.UsersFile = "" },
		"realtime by count": func(s *spec) { s.Scenario = "realtime" },
		"url":               func(s *spec) { s.BaseURL = "http://user:pw@host" },
		"not prepared":      func(s *spec) { s.Scenario = "rules_owner" },
	} {
		s := testSpec(t, server, "read_one")
		change(&s)
		if output, stderr, code := runCommand(t, "run", s); code != exitInvalid || stderr == "" || len(output) != 0 {
			t.Errorf("%s: code %d output %v", name, code, output)
		}
	}
}

func TestDockerfileDefaultsAreTheConfiguredImages(t *testing.T) {
	raw, err := os.ReadFile("../configs/single-host.json")
	if err != nil {
		t.Skip("configs/single-host.json is outside of the build context")
	}
	var config struct{ Images map[string]string }
	if err := json.Unmarshal(raw, &config); err != nil {
		t.Fatal(err)
	}
	for _, path := range []string{"Dockerfile", "../extensions/goapp/Dockerfile"} {
		dockerfile, err := os.ReadFile(path)
		if err != nil {
			t.Fatal(err)
		}
		for name, image := range map[string]string{"GO_BUILDER_IMAGE": config.Images["go_builder"], "RUNTIME_IMAGE": config.Images["runtime"]} {
			if image == "" || !strings.Contains(string(dockerfile), "ARG "+name+"="+image+"\n") {
				t.Errorf("%s: %s differs from the configuration", path, name)
			}
		}
	}
}
