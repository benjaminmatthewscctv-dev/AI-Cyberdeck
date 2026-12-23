# deckgw - the egress gateway for a sealed lab (phase 2). A tiny HTTP/HTTPS forward proxy (tinyproxy) with a
# default-deny allowlist. The lab sits on an internal Docker network with no route out; its only egress is this
# proxy, and the proxy forwards ONLY to hosts the owner has approved (one regex per host in allow.txt). The
# config and allow.txt are bind-mounted from the engagement folder, so the dispatcher rewrites the allowlist on
# the host and reloads this container.
FROM alpine:3.20
RUN apk add --no-cache tinyproxy
EXPOSE 8888
# tinyproxy in the foreground, reading the engagement's mounted config.
ENTRYPOINT ["tinyproxy", "-d", "-c", "/etc/tinyproxy/tinyproxy.conf"]
