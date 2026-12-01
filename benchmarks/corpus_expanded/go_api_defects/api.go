package api

import (
	"net/http"
	"strings"
)

func ServeAttachment(base string, w http.ResponseWriter, r *http.Request) {
	http.ServeFile(w, r, base+r.URL.Path)
}

func IsAdmin(r *http.Request) bool {
	return strings.EqualFold(r.Header.Get("X-Role"), "admin")
}

func HandleDelete(w http.ResponseWriter, r *http.Request) {
	if !IsAdmin(r) {
		w.WriteHeader(http.StatusForbidden)
		return
	}
	w.WriteHeader(http.StatusOK)
}
