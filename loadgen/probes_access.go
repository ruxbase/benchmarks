package main

import (
	"context"
	"errors"
	"fmt"
	"net/http"
	"time"
)

const (
	probeDeliveryWait = 10 * time.Second
	probeSilence      = time.Second
)

// probeExpand requires that an expansion obeys the view rule of its target: the
// author of comment 0 is another user, whose record the caller may not view.
func probeExpand(ctx context.Context, c *checker) error {
	const reader, stranger = 0, 2
	want := c.e.fx.comment(0)
	path := recordsPath(commentsCollection) + "/" + want.ID
	type authored struct {
		comment
		Expand map[string]any `json:"expand"`
	}
	if err := allowJSON(c, "read comment", c.e.send(ctx, http.MethodGet, path+"?expand=author_id", reader, nil), func(got authored) bool {
		return got.comment == want && got.Expand["author_id"] == nil
	}); err != nil {
		return err
	}
	c.refused++ // the hidden author
	return c.refuseAll(map[string]reply{
		"cross-tenant comment": c.e.send(ctx, http.MethodGet, path+"?expand=post_id", stranger, nil),
		"anonymous comment":    c.anonymous(ctx, http.MethodGet, path+"?expand=post_id", nil),
	})
}

func probeStats(ctx context.Context, c *checker) error {
	const reader, stranger = 0, 2
	row := recordsPath(statsView) + "/" + recordID("g", 0)
	if err := allowJSON(c, "read own statistics", c.e.send(ctx, http.MethodGet, row, reader, nil),
		func(got statsRow) bool { return got.TenantID == tenantID(0) }); err != nil {
		return err
	}
	if err := c.refuseAll(map[string]reply{
		"cross-tenant statistics": c.e.send(ctx, http.MethodGet, row, stranger, nil),
		"anonymous statistics":    c.anonymous(ctx, http.MethodGet, row, nil),
	}); err != nil {
		return err
	}
	return c.refuseList("anonymous statistics list", c.anonymous(ctx, http.MethodGet, recordsPath(statsView), nil))
}

func probeRegister(ctx context.Context, c *checker) error {
	e, records := c.e, recordsPath(accountsCollection)
	name := "sh_probe_" + e.tag
	email := name + "@example.invalid"
	body := map[string]any{"username": name, "email": email, "password": e.secret, "passwordConfirm": e.secret}
	var created account
	if err := allowJSON(c, "anonymous registration", c.anonymous(ctx, http.MethodPost, records, body), func(got account) bool {
		created = got
		return got.Username == name && generatedID.MatchString(got.ID)
	}); err != nil {
		return err
	}
	path := records + "/" + created.ID
	token, o := e.api.login(ctx, accountsCollection, created.ID, email, e.secret)
	if o.kind != outcomeValid {
		return errors.New("the new account cannot sign in: " + o.note)
	}
	c.allowed++
	if err := allowJSON(c, "read own account", e.api.do(ctx, request{method: http.MethodGet, path: path, token: token}),
		func(got account) bool { return got == created }); err != nil {
		return err
	}
	if err := c.refuseAll(map[string]reply{
		"repeated registration":                  c.anonymous(ctx, http.MethodPost, records, body),
		"account read by another user":           e.send(ctx, http.MethodGet, path, 0, nil),
		"anonymous account read":                 c.anonymous(ctx, http.MethodGet, path, nil),
		"account update without a rule":          e.api.do(ctx, request{method: http.MethodPatch, path: path, token: token, body: map[string]any{"username": "refused"}}),
		"registration in the canonical users":    c.anonymous(ctx, http.MethodPost, recordsPath(usersCollection), body),
		"canonical post read by the new account": e.api.do(ctx, request{method: http.MethodGet, path: recordsPath(postsCollection) + "/" + postID(0), token: token}),
	}); err != nil {
		return err
	}
	if err := allowJSON(c, "account after the refused writes", c.admin.do(ctx, http.MethodGet, path, nil), func(got account) bool { return got == created }); err != nil {
		return err
	}
	_, err := c.admin.ok(ctx, "removing the probe account", http.MethodDelete, path, nil)
	return err
}

func probeAuth(ctx context.Context, c *checker) error {
	const self, other = 0, 1
	e, users := c.e, usersPath+"/records/"
	u := e.users[self]
	if _, o := e.api.login(ctx, usersCollection, u.id, u.email, u.password); o.kind != outcomeValid {
		return errors.New(o.note)
	}
	c.allowed++
	if err := allowJSON(c, "read own user", e.send(ctx, http.MethodGet, users+u.id, self, nil), func(got profile) bool { return got.ID == u.id }); err != nil {
		return err
	}
	tampered := u.token[:len(u.token)-8] + "AAAAAAAA"
	refresh := request{method: http.MethodPost, path: usersPath + "/auth-refresh"}
	withTampered := refresh
	withTampered.token = tampered
	return c.refuseAll(map[string]reply{
		"wrong password": c.anonymous(ctx, http.MethodPost, usersPath+"/auth-with-password",
			map[string]string{"identity": u.email, "password": "wrong-" + e.tag}),
		"read of another user":         e.send(ctx, http.MethodGet, users+userID(other), self, nil),
		"anonymous user read":          c.anonymous(ctx, http.MethodGet, users+u.id, nil),
		"update of the canonical user": e.send(ctx, http.MethodPatch, users+u.id, self, map[string]any{"username": "refused"}),
		"refresh without a token":      e.api.do(ctx, refresh),
		"refresh with a forged token":  e.api.do(ctx, withTampered),
		"read with a forged token":     e.api.do(ctx, request{method: http.MethodGet, path: users + u.id, token: tampered}),
	})
}

// probeExtension checks the route and the middleware of the runtime. The engine
// supports both runtimes, so a missing route is a deployment error.
func probeExtension(runtime string) probe {
	return func(ctx context.Context, c *checker) error {
		base := "/api/sh/" + runtime
		r := c.anonymous(ctx, http.MethodGet, base+"/route?n=3", nil)
		if r.status == http.StatusNotFound {
			return fmt.Errorf("the %s extensions are not deployed in this server", runtime)
		}
		if err := allowJSON(c, "route", r, func(got extensionReply) bool { return got == extensionReply{Runtime: runtime, N: 3, Square: 9} }); err != nil {
			return err
		}
		if err := c.refuse("route with invalid input", c.anonymous(ctx, http.MethodGet, base+"/route?n=-1", nil)); err != nil {
			return err
		}
		if r := c.anonymous(ctx, http.MethodGet, base+"/middleware", nil); r.status != http.StatusForbidden {
			return fmt.Errorf("the %s middleware did not refuse a request without the key (HTTP %d)", runtime, r.status)
		}
		c.refused++
		if o := c.e.extMiddleware(runtime)(ctx, newWorker(1, 0)); o.kind != outcomeValid {
			return errors.New(o.note)
		}
		c.allowed++
		return nil
	}
}

// probeRealtime publishes one event: a signed-in subscriber must receive it and
// an anonymous subscriber must not.
func probeRealtime(ctx context.Context, c *checker) error {
	const publisher, reader = 0, 3
	e := c.e
	watch := func(token string) (<-chan frame, func(), error) {
		s, err := e.api.connect(ctx, token, "")
		if err != nil {
			return nil, nil, err
		}
		if _, err := e.api.subscribe(ctx, s, token, eventsTopic); err != nil {
			s.close()
			return nil, nil, err
		}
		frames := make(chan frame, 8)
		go func() {
			defer close(frames)
			for {
				f, err := readFrame(s.reader)
				if err != nil {
					return
				}
				select {
				case frames <- f:
				default:
				}
			}
		}()
		return frames, s.close, nil
	}
	subscriber := e.subscribers()[reader]
	token, login := e.api.login(ctx, subscribersCollection, subscriber.id, subscriber.email, subscriber.password)
	if login.kind != outcomeValid {
		return errors.New("subscriber sign-in: " + login.note)
	}
	subscriber.token = token
	member, closeMember, err := watch(subscriber.token)
	if err != nil {
		return err
	}
	defer closeMember()
	guest, closeGuest, err := watch("")
	if err != nil {
		return err
	}
	defer closeGuest()

	title := "Probe " + e.tag
	event := map[string]any{"owner_id": userID(publisher), "title": title, "run": "probe", "seq": 1}
	forged := e.send(ctx, http.MethodPost, recordsPath(eventsCollection), reader, event)
	if err := errors.Join(c.refuse("publication for another owner", forged),
		c.refuse("anonymous publication", c.anonymous(ctx, http.MethodPost, recordsPath(eventsCollection), event))); err != nil {
		return err
	}
	var created item
	if err := allowJSON(c, "publication", e.send(ctx, http.MethodPost, recordsPath(eventsCollection), publisher, event), func(got item) bool {
		created = got
		return got.Title == title
	}); err != nil {
		return err
	}
	select {
	case f := <-member:
		if got, err := decode[recordEvent]([]byte(f.data)); err != nil || f.event != eventsTopic || got.Record.Title != title {
			return errors.New("the subscriber received another event")
		}
		c.allowed++
	case <-time.After(probeDeliveryWait):
		return errors.New("the subscriber did not receive the event")
	}
	select {
	case <-guest:
		return errors.New("an anonymous subscriber received an event or lost its connection")
	case <-time.After(probeSilence):
		c.refused++
	}
	return c.removeOwn(ctx, recordsPath(eventsCollection)+"/"+created.ID, publisher)
}
