# Production image: build the Vite app, serve it with nginx; nginx also proxies /api to the backend,
# so the browser talks to a single origin (no CORS, no hard-coded backend URL).
FROM node:22-alpine AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
# empty = same origin (/api via nginx). Set only if the API is on another domain.
ARG VITE_API_URL=""
ENV VITE_API_URL=$VITE_API_URL
RUN npm run build

FROM nginx:1.27-alpine
# BACKEND_URL is substituted into the nginx config at container start (nginx image templates feature)
ENV BACKEND_URL=http://backend:3001
COPY nginx.conf.template /etc/nginx/templates/default.conf.template
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 80
HEALTHCHECK --interval=30s --timeout=3s CMD wget -qO- http://127.0.0.1/healthz || exit 1
