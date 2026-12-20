# HTTPS hinter einem Reverse-Proxy

Die Anwendung spricht selbst kein HTTPS. Sie gehört hinter einen Reverse-Proxy, der das Zertifikat vorzeigt und die
Anfragen über HTTP an den Port der Anwendung weitergibt. In der Vorgabe (`HTTPS=true`) rechnet sie damit:

- Alle Cookies tragen `Secure`, der Browser sendet sie nur über HTTPS.
- Jede Antwort trägt `Strict-Transport-Security` (`HSTS_MAX_AGE`, Vorgabe ein Jahr).
- Meldet der Proxy einen Aufruf über HTTP (`X-Forwarded-Proto: http`), leitet die Anwendung auf HTTPS um.
- Wer die Anwendung am Proxy vorbei über HTTP öffnet, sieht auf der Anmeldeseite einen Hinweis; anmelden kann man
  sich so nicht.

## Einstellungen in `.env`

| Einstellung | Wert |
|---|---|
| `HTTPS` | `true` (Vorgabe). `false` nur für Entwicklung und Tests ohne HTTPS |
| `APP_BIND` | Proxy auf demselben Server: `127.0.0.1`. Proxy auf einem anderen Server: die Adresse dieses Servers im Netz zum Proxy |
| `APP_PORT` | Port, an den der Proxy weitergibt (Vorgabe 8000) |
| `FORWARDED_ALLOW_IPS` | Adresse des Proxys, wie sie bei der Anwendung ankommt; mehrere mit Komma, auch als Netz |
| `HSTS_MAX_AGE` | Sekunden; `0` sendet die Kopfzeile nicht (etwa wenn der Proxy sie selbst setzt) |

`FORWARDED_ALLOW_IPS` bestimmt, wem die Anwendung die Kopfzeile `X-Forwarded-For` glaubt. Steht der Proxy nicht
darin, läuft alles, aber die Anwendung sieht für alle Benutzer die Adresse des Proxys: Die Sperre nach
Fehlversuchen zählt dann alle zusammen. Welche Adresse ankommt:

- Proxy auf einem anderen Server: dessen Adresse, etwa `10.0.0.5`.
- Proxy auf demselben Server: die Adresse des Docker-Netzes, nicht `127.0.0.1`. Am einfachsten das Netz angeben,
  aus dem Docker seine Netze nimmt: `172.16.0.0/12`.

Ob es stimmt, zeigt ein Fehlversuch bei der Anmeldung; im Protokoll steht danach die Adresse des Aufrufers:

```bash
docker compose logs app | grep "Anmeldung fehlgeschlagen" | tail -1
```

Der Port der Anwendung soll nur für den Proxy erreichbar sein (`APP_BIND`, sonst eine Regel der Firewall): Wer ihn
direkt erreicht, kann `X-Forwarded-For` nicht fälschen, umgeht aber den Proxy.

## Was der Proxy tun muss

- HTTP auf HTTPS umleiten.
- `Host` unverändert weitergeben und `X-Forwarded-For` sowie `X-Forwarded-Proto` setzen.
- Uploads bis 512 MB durchlassen (`UPLOAD_REQUEST_MAX_MB`).

Caddy, Traefik und Nginx Proxy Manager setzen die Kopfzeilen von sich aus. Für nginx:

```nginx
server {
    listen 443 ssl;
    server_name immobilien.example.org;
    ssl_certificate     /etc/ssl/immobilien.pem;
    ssl_certificate_key /etc/ssl/immobilien.key;
    client_max_body_size 512m;

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 300s;
    }
}
server {
    listen 80;
    server_name immobilien.example.org;
    return 308 https://$host$request_uri;
}
```

Für Caddy genügt:

```
immobilien.example.org {
    reverse_proxy 127.0.0.1:8000
}
```

## Prüfen

```bash
curl -sI https://immobilien.example.org/anmelden | grep -i -E "set-cookie|strict-transport"
```

Das Cookie endet auf `Secure`, und `strict-transport-security` ist gesetzt.
