package main

import (
	"bytes"
	"cmp"
	"context"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"
)

// fakeServer answers the few API calls that the tests need. corrupt changes a
// successful JSON response, to imitate a server that answers 200 with wrong data.
type fakeServer struct {
	t        *testing.T
	fx       *fixture
	mu       sync.Mutex
	patched  map[string]post
	created  map[string]map[string]any
	order    map[string][]string // created ids by collection
	names    []string            // collections made by prepare
	deleted  map[string]int
	streams  map[string]chan string
	logins   int
	clients  int
	nextID   int
	limited  bool
	echo     int      // send every realtime event this many extra times, late
	requests int      // all requests
	status   int      // answer everything with this status
	replay   bool     // send the events after Last-Event-ID to a reconnected client
	history  []string // published events, in order
	corrupt  func(path string, value map[string]any)
}

func newFakeServer(t *testing.T) (*fakeServer, *httptest.Server) {
	f := &fakeServer{t: t, fx: testFixture(t), patched: map[string]post{}, created: map[string]map[string]any{}, order: map[string][]string{},
		deleted: map[string]int{}, streams: map[string]chan string{}}
	mux := http.NewServeMux()
	mux.HandleFunc("POST /api/collections/{collection}/auth-with-password", f.login)
	mux.HandleFunc("GET /api/collections/{collection}/records/{id}", f.view)
	mux.HandleFunc("GET /api/collections/{collection}/records", f.list)
	mux.HandleFunc("POST /api/collections/{collection}/records", f.create)
	mux.HandleFunc("PATCH /api/collections/bench_posts/records/{id}", f.patch)
	mux.HandleFunc("DELETE /api/collections/{collection}/records/{id}", f.remove)
	mux.HandleFunc("GET /api/realtime", f.stream)
	f.adminRoutes(mux)
	mux.HandleFunc("POST /api/realtime", func(w http.ResponseWriter, _ *http.Request) { w.WriteHeader(http.StatusNoContent) })
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		f.mu.Lock()
		f.requests++
		f.mu.Unlock()
		if f.status != 0 {
			http.Error(w, "{}", f.status)
			return
		}
		mux.ServeHTTP(w, r)
	}))
	t.Cleanup(server.Close)
	return f, server
}

func fakeToken(id string) string {
	claims := fmt.Sprintf(`{"id":%q,"type":"auth","exp":%d}`, id, time.Now().Add(24*time.Hour).Unix())
	return "h." + base64.RawURLEncoding.EncodeToString([]byte(claims)) + ".s"
}

func (f *fakeServer) reply(w http.ResponseWriter, path string, value any) {
	raw, _ := json.Marshal(value)
	generic := map[string]any{}
	_ = json.Unmarshal(raw, &generic)
	if f.corrupt != nil {
		f.corrupt(path, generic)
	}
	_ = json.NewEncoder(w).Encode(generic)
}

func (f *fakeServer) login(w http.ResponseWriter, r *http.Request) {
	var form struct{ Identity string }
	_ = json.NewDecoder(r.Body).Decode(&form)
	f.mu.Lock()
	f.logins++
	f.mu.Unlock()
	if collection := r.PathValue("collection"); collection == "_superusers" {
		f.reply(w, r.URL.Path, map[string]any{"token": adminToken})
		return
	} else if collection == accountsCollection {
		f.mu.Lock()
		defer f.mu.Unlock()
		for _, id := range f.order[collection] {
			if f.created[id]["email"] == form.Identity {
				f.reply(w, r.URL.Path, map[string]any{"token": fakeToken(id), "record": map[string]any{"id": id, "email": form.Identity}})
				return
			}
		}
	}
	var u int
	_, _ = fmt.Sscanf(form.Identity, "bench%03d@example.invalid", &u)
	id := userID(u)
	if r.PathValue("collection") == subscribersCollection {
		id = recordID("w", u)
	}
	f.reply(w, r.URL.Path, map[string]any{"token": fakeToken(id), "record": map[string]any{"id": id, "email": form.Identity}})
}

func (f *fakeServer) row(i int) post {
	if row, ok := f.patched[postID(i)]; ok {
		return row
	}
	return f.fx.post(i)
}

func (f *fakeServer) view(w http.ResponseWriter, r *http.Request) {
	f.mu.Lock()
	defer f.mu.Unlock()
	id := r.PathValue("id")
	if r.PathValue("collection") == "bench_posts" {
		i, _ := strconv.ParseInt(id[1:], 16, 64)
		f.reply(w, r.URL.Path, f.row(int(i)))
		return
	}
	if row, ok := f.created[id]; ok {
		f.reply(w, r.URL.Path, row)
		return
	}
	if r.PathValue("collection") == "bench_users" {
		u, _ := strconv.ParseInt(id[1:], 16, 64)
		f.reply(w, r.URL.Path, profile{id, tenantID(userTenant(int(u))), "bench_user_" + pad3(int(u))})
		return
	}
	http.Error(w, "{}", http.StatusNotFound)
}

// list serves the canonical posts of the caller's tenant and the created records.
func (f *fakeServer) list(w http.ResponseWriter, r *http.Request) {
	f.mu.Lock()
	defer f.mu.Unlock()
	collection, q := r.PathValue("collection"), r.URL.Query()
	if collection == metaCollection && len(f.names) == 0 {
		items := []metaRecord{{"fixture", "42:1000"}, {"rows:" + createdPosts, "0"}, {"rows:" + deletesCollection, "7"}, {"rows:" + eventsCollection, "0"}, {"rows:" + subscribersCollection, "200"}}
		f.reply(w, r.URL.Path, map[string]any{"items": items})
		return
	}
	var rows []any
	if collection == postsCollection {
		for _, row := range f.queryPosts(int(callerIndex(r))/2, q) {
			rows = append(rows, row)
		}
	} else {
		ids := slices.Sorted(slices.Values(f.order[collection]))
		for _, id := range ids {
			if row := f.created[id]; collection != ownedCollection || r.Header.Get("Authorization") == adminToken || row["owner_id"] == userID(int(callerIndex(r))) {
				rows = append(rows, row)
			}
		}
	}
	page, perPage := 1, 30
	_, _ = fmt.Sscan(q.Get("page"), &page)
	_, _ = fmt.Sscan(q.Get("perPage"), &perPage)
	from := min((page-1)*perPage, len(rows))
	total := len(rows)
	if q.Get("skipTotal") == "1" {
		total = -1
	}
	f.reply(w, r.URL.Path, map[string]any{"items": rows[from:min(from+perPage, len(rows))], "totalItems": total})
}

func callerIndex(r *http.Request) (index int64) {
	parts := strings.Split(r.Header.Get("Authorization"), ".")
	if len(parts) != 3 {
		return 0
	}
	claims, _ := base64.RawURLEncoding.DecodeString(parts[1])
	var user struct{ ID string }
	_ = json.Unmarshal(claims, &user)
	index, _ = strconv.ParseInt(user.ID[1:], 16, 64)
	return index
}

// queryPosts evaluates the filters of the query scenarios by brute force, without
// the ordered index that the generator uses for its expectations.
func (f *fakeServer) queryPosts(tenant int, q url.Values) []post {
	rows := []post{}
	for i := tenant; i < f.fx.posts; i += tenantCount {
		if row := f.row(i); matchesFilter(row, q.Get("filter")) {
			rows = append(rows, row)
		}
	}
	slices.SortStableFunc(rows, func(a, b post) int {
		switch q.Get("sort") {
		case "n,id":
			return cmp.Or(cmp.Compare(*a.N, *b.N), strings.Compare(a.ID, b.ID))
		case "-n,-id":
			return cmp.Or(cmp.Compare(*b.N, *a.N), strings.Compare(b.ID, a.ID))
		}
		return strings.Compare(a.ID, b.ID)
	})
	return rows
}

func matchesFilter(row post, filter string) bool {
	for condition := range strings.SplitSeq(filter, " && ") {
		if condition == "" {
			continue
		}
		field, rest, _ := strings.Cut(condition, " ")
		operator, value, _ := strings.Cut(rest, " ")
		text := map[string]string{"title": row.Title, "category_id": row.CategoryID, "published": strconv.FormatBool(*row.Published)}[field]
		number, _ := strconv.ParseInt(value, 10, 64)
		ok := false
		switch operator {
		case "=":
			ok = text == strings.Trim(value, `"`)
		case "~":
			ok = strings.Contains(text, strings.Trim(value, `"`))
		case ">=":
			ok = *row.N >= number
		case "<":
			ok = *row.N < number
		}
		if !ok {
			return false
		}
	}
	return true
}

func (f *fakeServer) create(w http.ResponseWriter, r *http.Request) {
	row := map[string]any{}
	_ = json.NewDecoder(r.Body).Decode(&row)
	f.mu.Lock()
	defer f.mu.Unlock()
	f.reply(w, r.URL.Path, f.store(r.PathValue("collection"), row))
}

func (f *fakeServer) store(collection string, row map[string]any) map[string]any {
	id, _ := row["id"].(string)
	if id == "" {
		f.nextID++
		id = fmt.Sprintf("n%014d", f.nextID)
		row["id"] = id
	}
	if runtime, ok := map[string]string{jsItemsCollection: "js:", goItemsCollection: "go:"}[collection]; ok {
		row["stamp"] = runtime + row["title"].(string)
	}
	if f.created[id] == nil {
		f.order[collection] = append(f.order[collection], id)
	}
	f.created[id] = row
	if collection == eventsCollection {
		raw, _ := json.Marshal(map[string]any{"action": "create", "record": row})
		event := fmt.Sprintf("id:%s\nevent:%s\ndata:%s\n\n", id, eventsTopic, raw)
		f.history = append(f.history, event)
		for _, stream := range f.streams {
			stream <- event
			for range f.echo {
				time.AfterFunc(200*time.Millisecond, func() { stream <- event })
			}
		}
	}
	return row
}

func (f *fakeServer) patch(w http.ResponseWriter, r *http.Request) {
	id := r.PathValue("id")
	i, _ := strconv.ParseInt(id[1:], 16, 64)
	f.mu.Lock()
	defer f.mu.Unlock()
	row := f.row(int(i))
	_ = json.NewDecoder(r.Body).Decode(&row)
	f.patched[id] = row
	f.reply(w, r.URL.Path, row)
}

func (f *fakeServer) remove(w http.ResponseWriter, r *http.Request) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.deleted[r.PathValue("id")]++
	delete(f.created, r.PathValue("id"))
	w.WriteHeader(http.StatusNoContent)
}

func (f *fakeServer) stream(w http.ResponseWriter, r *http.Request) {
	f.mu.Lock()
	f.clients++
	id := fmt.Sprintf("client%d", f.clients)
	events := make(chan string, 1000)
	f.streams[id] = events
	if last := r.Header.Get("Last-Event-ID"); f.replay && last != "" {
		from := slices.IndexFunc(f.history, func(event string) bool { return strings.HasPrefix(event, "id:"+last+"\n") })
		for _, event := range f.history[from+1:] {
			events <- event
		}
	}
	f.mu.Unlock()
	fmt.Fprintf(w, "id:%s\nevent:PB_CONNECT\ndata:{\"clientId\":%q}\n\n", id, id)
	w.(http.Flusher).Flush()
	for {
		select {
		case <-r.Context().Done():
			f.mu.Lock()
			delete(f.streams, id)
			f.mu.Unlock()
			return
		case event := <-events:
			fmt.Fprint(w, event)
			w.(http.Flusher).Flush()
		}
	}
}

const testPassword = "fixture-password-value"

func testSpec(t *testing.T, server *httptest.Server, scenario string) spec {
	t.Helper()
	t.Setenv("TMPDIR", t.TempDir())
	users := map[string]map[string]string{}
	for u := range userCount {
		users[userID(u)] = map[string]string{"email": "bench" + pad3(u) + "@example.invalid", "password": testPassword}
	}
	raw, _ := json.Marshal(users)
	path := filepath.Join(t.TempDir(), "users.json")
	if err := os.WriteFile(path, raw, 0o600); err != nil {
		t.Fatal(err)
	}
	return spec{Schema: 1, TrialID: "t001", Scenario: scenario, Model: "count", Concurrency: 4, Requests: 40, Seed: 7,
		TimeoutMS: 5000, BaseURL: server.URL, PostCount: testPosts, FixtureSeed: 42, UsersFile: path}
}

// runCommand runs the subcommand as the runner does, and returns its output.
func runCommand(t *testing.T, command string, s spec) (map[string]any, string, int) {
	t.Helper()
	raw, _ := json.Marshal(s)
	var stdout, stderr bytes.Buffer
	code := execute(context.Background(), []string{command}, bytes.NewReader(raw), &stdout, &stderr)
	output := map[string]any{}
	_ = json.Unmarshal(stdout.Bytes(), &output)
	text := stdout.String() + stderr.String()
	if strings.Contains(text, testPassword) || strings.Contains(text, fakeToken(userID(0))[:20]) || strings.Contains(stderr.String(), s.BaseURL) {
		t.Fatalf("output leaks a secret or the server address: %s", text)
	}
	return output, stderr.String(), code
}
