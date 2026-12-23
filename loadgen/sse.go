package main

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"strings"
	"time"
)

const (
	connectEventName = "PB_CONNECT"
	resyncEventName  = "PB_RESYNC_REQUIRED"
	eventsTopic      = eventsCollection + "/*"
	maxFrameBytes    = 1 << 20
)

type frame struct {
	id, event, data string
}

// readFrame reads the next server-sent event.
func readFrame(reader *bufio.Reader) (frame, error) {
	var f frame
	size := 0
	for {
		line, err := reader.ReadString('\n')
		if err != nil {
			return frame{}, err
		}
		if size += len(line); size > maxFrameBytes {
			return frame{}, errors.New("event too large")
		}
		line = strings.TrimRight(line, "\r\n")
		if line == "" {
			if f.data != "" || f.event != "" {
				return f, nil
			}
			continue
		}
		name, value, _ := strings.Cut(line, ":")
		value = strings.TrimPrefix(value, " ")
		switch name {
		case "id":
			f.id = value
		case "event":
			f.event = value
		case "data":
			f.data += value
		}
	}
}

type stream struct {
	body     io.Closer
	cancel   context.CancelFunc
	reader   *bufio.Reader
	clientID string
}

func (s *stream) close() {
	s.cancel()
	s.body.Close()
}

// connect opens a realtime connection and waits for its client id. The
// subscription is a separate request.
func (c *client) connect(ctx context.Context, token, lastEventID string) (*stream, error) {
	ctx, cancel := context.WithCancel(ctx)
	timer := time.AfterFunc(c.timeout, cancel) // only for the handshake: the stream is long lived
	defer timer.Stop()
	r := request{method: http.MethodGet, path: "/api/realtime", token: token, header: http.Header{"Accept": {"text/event-stream"}}}
	if lastEventID != "" {
		r.header.Set("Last-Event-ID", lastEventID)
	}
	req, err := c.newRequest(ctx, r)
	if err != nil {
		cancel()
		return nil, err
	}
	res, err := c.http.Do(req)
	if err != nil {
		cancel()
		return nil, errors.New("realtime connection failed")
	}
	s := &stream{body: res.Body, cancel: cancel, reader: bufio.NewReader(res.Body)}
	if res.StatusCode != http.StatusOK {
		s.close()
		return nil, fmt.Errorf("realtime connection: HTTP %d", res.StatusCode)
	}
	first, err := readFrame(s.reader)
	hello := struct{ ClientID string }{}
	if err != nil || first.event != connectEventName || json.Unmarshal([]byte(first.data), &hello) != nil || hello.ClientID == "" {
		s.close()
		return nil, errors.New("realtime connection did not start with a client id")
	}
	s.clientID = hello.ClientID
	return s, nil
}

// subscribe sets the topics of the connection. Its acknowledgement is not a delivery.
func (c *client) subscribe(ctx context.Context, s *stream, token string, topics ...string) (time.Duration, error) {
	r := c.do(ctx, request{method: http.MethodPost, path: "/api/realtime", token: token,
		body: map[string]any{"clientId": s.clientID, "subscriptions": topics}})
	if r.err != nil || r.status != http.StatusNoContent {
		return 0, fmt.Errorf("realtime subscription failed (HTTP %d)", r.status)
	}
	return r.latency, nil
}

type recordEvent struct {
	Action string `json:"action"`
	Record struct {
		OwnerID string `json:"owner_id"`
		Run     string `json:"run"`
		Seq     *int   `json:"seq"`
		Title   string `json:"title"`
	} `json:"record"`
}
