# The same PostgreSQL as the server, plus age, which encrypts, and rclone, which sends copies away.
FROM postgres:18.7-alpine@sha256:8b91ad9fee480dd9c050dd82285299bd6922db2a7cf19afb00fdb936ec561ce5
RUN apk add --no-cache age rclone && install -d -m 700 /backups
COPY backup.sh /backup.sh
ENTRYPOINT ["sh", "/backup.sh"]
