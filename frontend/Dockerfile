# Part 1: use Node to turn the React code into plain HTML, CSS and JavaScript
FROM node:24-slim AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
RUN npm run build

# Part 2: keep only the finished pages, with a small web server (nginx)
FROM nginxinc/nginx-unprivileged:stable-alpine
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 8080
