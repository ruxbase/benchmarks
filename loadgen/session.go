package main

import (
	"context"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"time"
)

const (
	usersCollection   = "bench_users"
	usersPath         = "/api/collections/" + usersCollection
	loginParallelism  = 8
	minTokenRemaining = 30 * time.Minute
)

type user struct {
	id, email, password, token string
}

// loadUsers reads the users.local.json of seed_ruxbase.py.
func loadUsers(path string) ([]user, string, error) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return nil, "", errors.New("cannot read users_file")
	}
	var entries map[string]struct{ Email, Password string }
	if err := json.Unmarshal(raw, &entries); err != nil || len(entries) != userCount {
		return nil, "", fmt.Errorf("users_file must contain the %d fixture users", userCount)
	}
	users := make([]user, userCount)
	for i := range users {
		entry, ok := entries[userID(i)]
		if !ok || entry.Email == "" || entry.Password == "" {
			return nil, "", errors.New("users_file has an incomplete fixture user")
		}
		users[i] = user{id: userID(i), email: entry.Email, password: entry.Password}
	}
	digest := sha256.Sum256(raw)
	return users, hex.EncodeToString(digest[:8]), nil
}

type authResponse struct {
	Token  string `json:"token"`
	Record struct {
		ID    string `json:"id"`
		Email string `json:"email"`
	} `json:"record"`
}

// verifyAuth checks that the response authenticates the expected record.
func verifyAuth(body []byte, id, email string) error {
	response, err := decode[authResponse](body)
	if err != nil {
		return err
	}
	return expect(response.Record.ID == id && response.Record.Email == email && tokenValid(response.Token, id, 0))
}

// tokenValid checks the claims of an auth token (the signature is the server's concern).
func tokenValid(token, id string, remaining time.Duration) bool {
	parts := strings.Split(token, ".")
	if len(parts) != 3 {
		return false
	}
	payload, err := base64.RawURLEncoding.DecodeString(parts[1])
	if err != nil {
		return false
	}
	var claims struct {
		ID   string  `json:"id"`
		Type string  `json:"type"`
		Exp  float64 `json:"exp"`
	}
	return json.Unmarshal(payload, &claims) == nil && claims.ID == id && claims.Type == "auth" &&
		time.Unix(int64(claims.Exp), 0).After(time.Now().Add(remaining))
}

func (c *client) login(ctx context.Context, collection, id, email, password string) (string, outcome) {
	r := c.do(ctx, request{method: http.MethodPost, path: "/api/collections/" + collection + "/auth-with-password",
		body: map[string]string{"identity": email, "password": password}})
	o := evaluate("POST auth-with-password", r, http.StatusOK, func(body []byte) error { return verifyAuth(body, id, email) })
	if o.kind != outcomeValid {
		return "", o
	}
	response, _ := decode[authResponse](r.body)
	return response.Token, o
}

func (c *client) adminLogin(ctx context.Context, email, password string) (string, error) {
	r := c.do(ctx, request{method: http.MethodPost, path: "/api/collections/_superusers/auth-with-password",
		body: map[string]string{"identity": email, "password": password}})
	response, err := decode[authResponse](r.body)
	if r.err != nil || r.status != http.StatusOK || err != nil || response.Token == "" {
		return "", fmt.Errorf("superuser authentication failed (HTTP %d)", r.status)
	}
	return response.Token, nil
}

// signIn gives every user a valid token before the timed window. Password hashing
// is deliberately slow, so the tokens of the previous trial are reused while the
// server still accepts them (cache is a private file; "" disables it).
func (c *client) signIn(ctx context.Context, collection string, users []user, cache string) error {
	cached := readTokens(cache)
	var mu sync.Mutex
	var firstErr error
	jobs := make(chan int)
	var wg sync.WaitGroup
	for range loginParallelism {
		wg.Go(func() {
			for i := range jobs {
				u := &users[i]
				if token := cached[u.id]; tokenValid(token, u.id, minTokenRemaining) && c.tokenAccepted(ctx, collection, *u, token) {
					u.token = token
					continue
				}
				token, o := c.login(ctx, collection, u.id, u.email, u.password)
				if o.kind != outcomeValid {
					mu.Lock()
					firstErr = errors.Join(firstErr, fmt.Errorf("fixture user sign-in failed: %s", o.note))
					mu.Unlock()
				}
				u.token = token
			}
		})
	}
	for i := range users {
		jobs <- i
	}
	close(jobs)
	wg.Wait()
	if firstErr != nil {
		return errors.New(strings.SplitN(firstErr.Error(), "\n", 2)[0])
	}
	writeTokens(cache, users)
	return nil
}

// useTokens takes the tokens that the warm-up has just verified, without sending a
// request. Without a complete cache (a run without a warm-up) it signs in.
func (c *client) useTokens(ctx context.Context, collection string, users []user, cache string) error {
	cached := readTokens(cache)
	for i := range users {
		token := cached[users[i].id]
		if !tokenValid(token, users[i].id, minTokenRemaining) {
			return c.signIn(ctx, collection, users, cache)
		}
		users[i].token = token
	}
	return nil
}

func (c *client) tokenAccepted(ctx context.Context, collection string, u user, token string) bool {
	r := c.do(ctx, request{method: http.MethodGet, path: recordsPath(collection) + "/" + u.id, token: token})
	return r.err == nil && r.status == http.StatusOK
}

func tokenCachePath(fingerprint string) string {
	return filepath.Join(os.TempDir(), "rbsh-tokens-"+fingerprint+".json")
}

func readTokens(path string) map[string]string {
	tokens := map[string]string{}
	info, err := os.Lstat(path)
	if err != nil || !info.Mode().IsRegular() || info.Mode().Perm() != 0o600 {
		return tokens
	}
	raw, err := os.ReadFile(path)
	if err != nil || json.Unmarshal(raw, &tokens) != nil {
		return map[string]string{}
	}
	return tokens
}

// writeTokens is best effort: without the cache the next trial signs in again.
func writeTokens(path string, users []user) {
	if path == "" {
		return
	}
	tokens := make(map[string]string, len(users))
	for _, u := range users {
		tokens[u.id] = u.token
	}
	raw, err := json.Marshal(tokens)
	if err != nil {
		return
	}
	temporary, err := os.CreateTemp(filepath.Dir(path), ".rbsh-tokens-*") // mode 0600
	if err != nil {
		return
	}
	defer os.Remove(temporary.Name())
	_, writeErr := temporary.Write(raw)
	if closeErr := temporary.Close(); writeErr == nil && closeErr == nil {
		_ = os.Rename(temporary.Name(), path)
	}
}
