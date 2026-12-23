// The transport, the closed load loop (load.go) and the SSE connect, subscribe and
// receive sequence (sse.go) are adapted from bench/main.go and bench/matched.go of
// github.com/ruxbase/ruxbase at commit 1b862c35.
package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"time"
)

const (
	userAgent        = "ruxbase-single-host-loadgen"
	maxResponseBytes = 8 << 20
)

type client struct {
	base    string
	timeout time.Duration
	http    *http.Client
}

func newClient(base string, timeout time.Duration, connections int) *client {
	return &client{base: base, timeout: timeout, http: &http.Client{
		Transport: &http.Transport{
			MaxIdleConns:        connections,
			MaxIdleConnsPerHost: connections,
			IdleConnTimeout:     90 * time.Second,
			DisableCompression:  true, // bodies are measured and verified uncompressed
		},
		// Never send credentials to a redirect destination.
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
	}}
}

type request struct {
	method string
	path   string
	token  string
	body   any
	header http.Header
}

type reply struct {
	status  int
	body    []byte
	latency time.Duration // until the last body byte
	err     error
}

func (c *client) do(ctx context.Context, r request) reply {
	ctx, cancel := context.WithTimeout(ctx, c.timeout)
	defer cancel()
	req, err := c.newRequest(ctx, r)
	if err != nil {
		return reply{err: err}
	}
	start := time.Now()
	res, err := c.http.Do(req)
	if err != nil {
		return reply{latency: time.Since(start), err: err}
	}
	defer res.Body.Close()
	raw, err := io.ReadAll(io.LimitReader(res.Body, maxResponseBytes+1))
	latency := time.Since(start)
	if err == nil && len(raw) > maxResponseBytes {
		err = errors.New("response too large")
	}
	if err != nil {
		return reply{latency: latency, err: err}
	}
	return reply{status: res.StatusCode, body: raw, latency: latency}
}

func (c *client) newRequest(ctx context.Context, r request) (*http.Request, error) {
	var body io.Reader
	if r.body != nil {
		raw, err := json.Marshal(r.body)
		if err != nil {
			return nil, err
		}
		body = bytes.NewReader(raw)
	}
	req, err := http.NewRequestWithContext(ctx, r.method, c.base+r.path, body)
	if err != nil {
		return nil, err
	}
	for key, values := range r.header {
		req.Header[key] = values
	}
	req.Header.Set("User-Agent", userAgent)
	if r.body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	if r.token != "" {
		req.Header.Set("Authorization", r.token)
	}
	return req, nil
}

func isTimeout(err error) bool {
	var netErr net.Error
	return errors.Is(err, context.DeadlineExceeded) || errors.As(err, &netErr) && netErr.Timeout()
}

// evaluate classifies a reply. verify runs only for the expected status, so a
// response with the right status and a wrong body is never a success.
func evaluate(label string, r reply, wantStatus int, verify func(body []byte) error) outcome {
	o := outcome{status: r.status, latency: r.latency}
	switch {
	case isTimeout(r.err):
		o.kind, o.note = outcomeTimeout, label+": timeout"
	case r.err != nil:
		o.kind, o.note = outcomeTransport, label+": transport error"
	case r.status != wantStatus && (r.status == 401 || r.status == 403 || r.status == 404):
		// Ruxbase answers 404 for a record that the caller's rule hides.
		o.kind, o.note = outcomeUnexpectedAuthz, fmt.Sprintf("%s: unexpected HTTP %d", label, r.status)
	case r.status != wantStatus:
		o.kind, o.note = outcomeHTTPError, fmt.Sprintf("%s: HTTP %d", label, r.status)
	default:
		if err := verify(r.body); err != nil {
			o.kind, o.note = outcomeIncorrectBody, label+": "+err.Error()
			if errors.Is(err, errForeignRecord) {
				o.kind = outcomeUnexpectedAuthz
			}
		}
	}
	return o
}

var errMismatch = errors.New("response content mismatch")

// decode returns the JSON value of the body. Errors never quote the body.
func decode[T any](body []byte) (T, error) {
	var value T
	if err := json.Unmarshal(body, &value); err != nil {
		return value, errors.New("response is not the expected JSON")
	}
	return value, nil
}

func expect(ok bool) error {
	if !ok {
		return errMismatch
	}
	return nil
}
