# The Apple Home bridge, for Docker on Linux (arm64 and amd64).
# See README.md; docker.sh builds and starts it.
FROM node:24-alpine
RUN apk add --no-cache ffmpeg
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --omit=dev --ignore-scripts --no-audit --no-fund && npm cache clean --force
COPY src ./src
ENV NODE_ENV=production \
    BLINK_APPLE_HOME_STATE=/state \
    BLINK_APPLE_HOME_CONTAINER=1
USER node
# Up to 45 seconds can go on waiting for a copy that was cut off.
HEALTHCHECK --interval=30s --timeout=10s --start-period=90s --retries=3 \
    CMD ["node", "src/status.js", "--health"]
CMD ["node", "src/main.js"]
