package main

import (
	"context"
	"net/http"
	"strconv"
)

type account struct {
	ID       string `json:"id"`
	Username string `json:"username"`
}

// register creates a new account without authentication.
func (e *env) register(ctx context.Context, _ *worker) outcome {
	k, _ := e.nextUser()
	name := "sh_" + e.tag + "_" + strconv.Itoa(k)
	email := name + "@example.invalid"
	r := e.api.do(ctx, request{method: http.MethodPost, path: recordsPath(accountsCollection), body: map[string]any{
		"username": name, "email": email, "password": e.secret, "passwordConfirm": e.secret}})
	var got account
	o := evaluate("POST account", r, http.StatusOK, func(body []byte) error {
		var err error
		if got, err = decode[account](body); err != nil {
			return err
		}
		return expect(generatedID.MatchString(got.ID) && got.Username == name)
	})
	if o.kind == outcomeValid && k%50 == 0 { // password hashing makes these read-backs expensive
		e.acks.add(func(ctx context.Context) error {
			if _, login := e.api.login(ctx, accountsCollection, got.ID, email, e.secret); login.kind != outcomeValid {
				return errNotPersisted
			}
			return nil
		})
	}
	return o
}

func (e *env) authPassword(ctx context.Context, w *worker) outcome {
	u := e.users[pickUser(w)]
	_, o := e.api.login(ctx, usersCollection, u.id, u.email, u.password)
	return o
}

func (e *env) tokenRefresh(ctx context.Context, w *worker) outcome {
	u := e.users[pickUser(w)]
	r := e.api.do(ctx, request{method: http.MethodPost, path: usersPath + "/auth-refresh", token: u.token})
	return evaluate("POST auth-refresh", r, http.StatusOK, func(body []byte) error { return verifyAuth(body, u.id, u.email) })
}

type profile struct {
	ID       string `json:"id"`
	TenantID string `json:"tenant_id"`
	Username string `json:"username"`
}

// authRead reads the caller's own auth record.
func (e *env) authRead(ctx context.Context, w *worker) outcome {
	u := pickUser(w)
	r := e.send(ctx, http.MethodGet, usersPath+"/records/"+userID(u), u, nil)
	return evaluate("GET own user", r, http.StatusOK, func(body []byte) error {
		got, err := decode[profile](body)
		if err != nil {
			return err
		}
		return expect(got == profile{userID(u), tenantID(userTenant(u)), "bench_user_" + pad3(u)})
	})
}

func pad3(n int) string {
	s := strconv.Itoa(1000 + n)
	return s[len(s)-3:]
}
