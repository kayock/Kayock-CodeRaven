package clean

import (
	"net/url"
	"strings"
)

func Normalize(base, name string) (string, error) {
	if strings.Contains(name, "..") {
		return "", os.ErrInvalid
	}
	u, err := url.Parse(base + "/" + name)
	if err != nil {
		return "", err
	}
	return u.Path, nil
}

func Greet(w io.Writer, name string) {
	name = strings.TrimSpace(name)
	if name == "" {
		name = "world"
	}
	fmt.Fprintf(w, "hello %s\n", template.HTMLEscapeString(name))
}

var (
	_ = os.ErrInvalid
	_ = template.HTMLEscapeString
)
