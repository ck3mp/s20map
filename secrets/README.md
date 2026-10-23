# Secrets for docker compose

Compose mounts two files from this directory into the container at `/run/secrets/`;
the app reads them through `SWITCHBOT_PASSWORD_FILE` and `APP_AUTH_PASSWORD_FILE`.
Everything in this directory except this README is gitignored.

```bash
printf '%s' 'your SwitchBot app password' > secrets/switchbot_password.txt
printf '%s' 'password for the web UI'     > secrets/app_password.txt
chmod 600 secrets/*.txt
```

A trailing newline is tolerated, so `echo` works too. To avoid storing the UI password in
plain text, put a bcrypt hash in `app_password.txt` instead and point compose at it via
`APP_AUTH_PASSWORD_HASH_FILE` (generate one with `uv run s20map hash` or
`docker compose run --rm s20map hash`).
