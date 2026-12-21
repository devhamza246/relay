FROM nginxinc/nginx-unprivileged:1.31-alpine
# 1.30-alpine still ships nginx 1.30.6 (CRITICAL CVE-2026-113425, fixed in 1.30.7/1.31.x); apk upgrade picks up the rest. CI Trivy gate is blocking.
USER root
RUN apk upgrade --no-cache
USER 101
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY index.html logo.svg archivo.woff2 demo.css demo.js reveal.js widget.js tour.js /usr/share/nginx/html/
EXPOSE 8080
