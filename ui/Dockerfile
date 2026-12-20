FROM nginxinc/nginx-unprivileged:1.30-alpine
# The base tag lags Alpine security fixes (brotli, nginx CRITICALs fixed upstream); CI's Trivy gate is blocking.
USER root
RUN apk upgrade --no-cache
USER 101
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY index.html logo.svg archivo.woff2 demo.css demo.js widget.js tour.js /usr/share/nginx/html/
EXPOSE 8080
