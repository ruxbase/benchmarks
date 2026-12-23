package main

import (
	"encoding/json"
	"net/http"
	"strconv"
	"strings"
	"testing"
)

const adminToken = "fake-admin-token"

// adminRoutes adds what prepare needs and the extension routes. The fake server
// has no access rules at all: check must fail against it.
func (f *fakeServer) adminRoutes(mux *http.ServeMux) {
	mux.HandleFunc("GET /api/settings", func(w http.ResponseWriter, r *http.Request) {
		f.reply(w, r.URL.Path, map[string]any{"batch": map[string]any{"enabled": true, "maxRequests": 50}, "rateLimits": map[string]any{"enabled": f.limited}})
	})
	mux.HandleFunc("GET /api/collections", func(w http.ResponseWriter, r *http.Request) {
		f.mu.Lock()
		defer f.mu.Unlock()
		items := []map[string]string{}
		for _, name := range append([]string{"bench_tenants", usersCollection, "bench_categories", postsCollection, commentsCollection}, f.names...) {
			items = append(items, map[string]string{"id": "id_" + name, "name": name})
		}
		f.reply(w, r.URL.Path, map[string]any{"items": items})
	})
	mux.HandleFunc("POST /api/collections", func(w http.ResponseWriter, r *http.Request) {
		var form struct{ Name string }
		_ = json.NewDecoder(r.Body).Decode(&form)
		f.mu.Lock()
		defer f.mu.Unlock()
		f.names = append(f.names, form.Name)
		f.reply(w, r.URL.Path, map[string]string{"id": "id_" + form.Name, "name": form.Name})
	})
	mux.HandleFunc("GET /api/collections/{collection}/rls", func(w http.ResponseWriter, r *http.Request) {
		f.reply(w, r.URL.Path, rlsState{Strict: true, ApplyStatus: "applied"})
	})
	mux.HandleFunc("POST /api/batch", f.batch)
	mux.HandleFunc("POST /api/collections/bench_users/auth-refresh", func(w http.ResponseWriter, r *http.Request) {
		u := int(callerIndex(r))
		f.reply(w, r.URL.Path, map[string]any{"token": fakeToken(userID(u)), "record": map[string]any{"id": userID(u), "email": "bench" + pad3(u) + "@example.invalid"}})
	})
	mux.HandleFunc("GET /api/sh/{runtime}/route", func(w http.ResponseWriter, r *http.Request) {
		n, _ := strconv.Atoi(r.URL.Query().Get("n"))
		f.reply(w, r.URL.Path, map[string]any{"runtime": r.PathValue("runtime"), "n": n, "square": n * n})
	})
	mux.HandleFunc("GET /api/sh/{runtime}/middleware", func(w http.ResponseWriter, r *http.Request) {
		f.reply(w, r.URL.Path, map[string]any{"runtime": r.PathValue("runtime"), "key": r.PathValue("runtime") + ":" + r.Header.Get("X-Sh-Key")})
	})
}

func (f *fakeServer) batch(w http.ResponseWriter, r *http.Request) {
	var form struct {
		Requests []struct {
			URL  string
			Body map[string]any
		}
	}
	_ = json.NewDecoder(r.Body).Decode(&form)
	f.mu.Lock()
	defer f.mu.Unlock()
	results := []map[string]any{}
	for _, item := range form.Requests {
		results = append(results, map[string]any{"status": 200, "body": f.store(strings.Split(item.URL, "/")[3], item.Body)})
	}
	_ = json.NewEncoder(w).Encode(results)
}

func adminSpec(s spec, names ...string) spec {
	s.Options = options{Scenarios: names, AdminEmail: "admin@example.invalid", AdminPassword: "admin-secret", DeletePool: 60, CascadePool: 30}
	return s
}

var preparedScenarios = []string{"batch_create", "delete", "cascade_delete", "auth_write", "register", "deep_paginate", "rules_public",
	"rules_authenticated", "rules_owner", "ext_js_hook", "ext_go_hook"}

func TestPrepareIsIdempotentAndItsScenariosRun(t *testing.T) {
	f, server := newFakeServer(t)
	s := testSpec(t, server, "read_one")
	first, stderr, code := runCommand(t, "prepare", adminSpec(s, preparedScenarios...))
	if code != 0 || first["collections"].(map[string]any)[deletesCollection] != 60.0 || first["collections"].(map[string]any)[childrenCollection] != 120.0 {
		t.Fatalf("%v %s", first, stderr)
	}
	collections := len(f.names)
	if second, stderr, code := runCommand(t, "prepare", adminSpec(s, preparedScenarios...)); code != 0 || len(second["collections"].(map[string]any)) != 0 || len(f.names) != collections {
		t.Fatalf("%v %s", second, stderr)
	}
	unprepared := []string{"paginate", "sort", "filtered", "filter_nonindexed", "filter_multi", "text_search", "count", "rules_tenant",
		"patch_multi", "auth_password", "token_refresh", "auth_read", "ext_js_route", "ext_go_route", "ext_js_middleware", "ext_go_middleware"}
	for _, name := range append(preparedScenarios, unprepared...) {
		f.patched = map[string]post{}
		s.Scenario, s.Requests = name, 30
		output, stderr, _ := runCommand(t, "run", s)
		// The fake server does not cascade, so only the read-back can notice it.
		wantFailures := name == "cascade_delete"
		if stderr != "" || number(t, output, "valid_ops") != 30 || (number(t, output, "semantic_failures") > 0) != wantFailures {
			t.Errorf("%s: %v %s", name, output, stderr)
		}
	}
}

func TestPrepareRefusesUnsuitableServers(t *testing.T) {
	f, server := newFakeServer(t)
	s := adminSpec(testSpec(t, server, ""), "rules_owner")
	f.limited = true
	if _, stderr, code := runCommand(t, "prepare", s); code != exitInvalid || !strings.Contains(stderr, "rate limits") {
		t.Fatal(stderr)
	}
	f.limited = false
	f.names = []string{ownedCollection} // left by an interrupted prepare
	if _, stderr, code := runCommand(t, "prepare", s); code != exitInvalid || !strings.Contains(stderr, "fresh database") {
		t.Fatal(stderr)
	}
}

func TestCheckFailsWhenTheServerIgnoresItsRules(t *testing.T) {
	_, server := newFakeServer(t)
	names := []string{"read_one", "mixed_80_20", "auth_read", "create", "delete", "cascade_delete", "auth_write", "register", "rules_public",
		"rules_authenticated", "rules_owner", "rules_rls", "rules_relation", "realtime", "ext_js_middleware"}
	s := adminSpec(testSpec(t, server, ""), names...)
	if _, stderr, code := runCommand(t, "prepare", s); code != 0 {
		t.Fatal(stderr)
	}
	output, _, code := runCommand(t, "check", s)
	if code != exitFailed || output["status"] != statusFail {
		t.Fatalf("%d %v", code, output)
	}
	for _, name := range names {
		if got := output["checks"].(map[string]any)[name].(map[string]any); got["status"] != statusFail {
			t.Errorf("%s passed on a server without rules: %v", name, got)
		}
	}
}
