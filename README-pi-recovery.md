# Ragnarök – Pi Runbook (Wiederinbetriebnahme & Betrieb)

Dieses Dokument beschreibt, wie der Raspberry Pi, auf dem Ragnarök läuft, nach
einem SD-Karten-Tod (oder einem Neuaufsetzen) wieder in Betrieb genommen wird –
und wie er sauber heruntergefahren wird, damit die Karte **nicht** wieder stirbt.

---

## 0. Was du brauchst

**Eine ordentliche microSD-Karte.**
- **NICHT** Intenso oder No-Name – die sterben im Dauerbetrieb (zweimal passiert).
- Empfohlen: **Samsung** oder **SanDisk**, idealerweise **High Endurance**
  (SanDisk High/Max Endurance, Samsung PRO Endurance). 32 GB reicht.

**Diese Dateien liegen NUR lokal (nicht im Git-Repo)** und müssen bei jedem
Rebuild auf den Pi kopiert werden. Sie liegen im lokalen Repo auf dem Mac:

| Datei                          | Inhalt                                  | Mac-Pfad |
|--------------------------------|-----------------------------------------|----------|
| `config.yaml`                  | Kamera-IPs, Zonen etc.                  | `~/TRI/Development/git/pidgeon-ragnarok/config.yaml` |
| `.env`                         | LinkTap-Secrets (Key, IDs)              | `~/TRI/Development/git/pidgeon-ragnarok/.env` |
| `<TUNNEL-ID>.json`             | cloudflared-Credentials                 | `~/.cloudflared/d240518f-b78f-4f0f-95a1-e9e44070cada.json` |
| `config.yml`                   | cloudflared-Tunnel-Config               | `~/.cloudflared/config.yml` |

**Gut zu wissen:**
- Der Cloudflare-Tunnel **`valhalla`** existiert dauerhaft bei Cloudflare – er muss
  **nicht** neu erstellt werden. Du verwendest die vorhandenen Credentials wieder.
- **Cloudflare Access** (die Login-Schranke für dich + Frau) ist im Cloudflare-
  Dashboard konfiguriert, nicht auf dem Pi. Sie überlebt jeden Pi-Rebuild und muss
  **nicht** neu eingerichtet werden.
- Der Pi hängt im **Opal-WLAN** (gleiches Netz wie die Kameras).

---

## 1. SD-Karte flashen (am Mac)

1. **Raspberry Pi Imager** öffnen (https://www.raspberrypi.com/software/).
2. **Choose OS** → *Raspberry Pi OS Lite (64-bit)* (kein Desktop nötig).
3. **Choose Storage** → die microSD (genau prüfen!).
4. Vor dem Schreiben **„Edit Settings"** (OS customisation):
   - **Hostname:** `ragnarok`
   - **Enable SSH** (Passwort oder SSH-Key)
   - **Username/Password** setzen (merken!)
   - **Configure wireless LAN:** SSID + Passwort des **Opal-Netzes**, Land `DE`
   - **Locale/Zeitzone** setzen
5. **Write** – und den **Verify**-Durchlauf NICHT abbrechen.

---

## 2. Pi booten + per SSH verbinden

1. microSD in den Pi, **dann** Strom dran. ~2 Minuten warten (erster Boot dauert).
2. Vom Mac verbinden:
   ```
   ssh ragnarok@ragnarok.local
   ```

**Stolperstein „Host key changed":** Nach jedem Neu-Flashen hat der Pi einen neuen
SSH-Schlüssel, und der Mac meckert („REMOTE HOST IDENTIFICATION HAS CHANGED"). Fix
am **Mac**:
```
ssh-keygen -R ragnarok.local
```
Danach `ssh ragnarok@ragnarok.local` erneut, mit `yes` bestätigen.

*(Optional, spart Passwort-Tipperei: einmal `ssh-copy-id ragnarok@ragnarok.local`.)*

---

## 3. Geheim-Dateien vom Mac auf den Pi kopieren

**Wichtig:** Befehle **einzeln** ausführen (nicht als Block einfügen – sonst
verhaken sich die Passwortabfragen). Alle vom **Mac**-Terminal:

```
scp ~/TRI/Development/git/pidgeon-ragnarok/config.yaml ragnarok@ragnarok.local:~/
```
```
scp ~/TRI/Development/git/pidgeon-ragnarok/.env ragnarok@ragnarok.local:~/
```
```
scp ~/.cloudflared/d240518f-b78f-4f0f-95a1-e9e44070cada.json ragnarok@ragnarok.local:~/
```
```
scp ~/.cloudflared/config.yml ragnarok@ragnarok.local:~/
```

Die Dateien landen im Home (`~`) des Pi. Das Setup-Skript verteilt sie von dort an
die richtigen Orte.

---

## 4. Setup-Skript ausführen (auf dem Pi)

`setup.sh` liegt im Repo. Falls nötig vom Mac rüberkopieren:
```
scp ~/TRI/Development/git/pidgeon-ragnarok/setup.sh ragnarok@ragnarok.local:~/
```

Auf dem **Pi** einmalig prüfen, dass oben im Skript die `REPO_URL` stimmt, dann:
```
bash setup.sh
```

Das Skript erledigt automatisch:
- System-Update + Pakete (git, python3-venv …)
- Repo klonen (oder `git pull`)
- venv anlegen + `pip install -e .`
- `config.yaml` **und** `.env` in den Projektordner kopieren
- cloudflared installieren, Config nach `/etc/cloudflared/` legen, Pfad fixen,
  als Dienst starten
- App als systemd-Dienst (`ragnarok.service`) anlegen und starten

Das Skript ist **wiederholbar** – falls etwas fehlt (z. B. eine Datei vergessen),
einfach die Datei nachkopieren und `bash setup.sh` erneut laufen lassen.

---

## 5. Prüfen, dass alles läuft

```
sudo systemctl status ragnarok cloudflared
```
Beide müssen `Active: active (running)` zeigen. (Mit `q` schließen.)

Lokaler Test, ob die App antwortet:
```
curl http://localhost:8500
```

Dann vom **Handy** (über Mobilfunk):
```
https://ragnarok.pidgeon-ragnarok.net
```
Es sollte zuerst die **Cloudflare-Access-Login-Seite** kommen (Mail + Einmalcode),
danach die App. Wenn ja: fertig.

**Abschlusstest des Autostarts:** Pi sauber neu starten (siehe unten), 2 Min warten,
URL erneut aufrufen – **ohne** irgendetwas von Hand zu starten. Kommt die App,
laufen beide Dienste autonom beim Boot.

---

## 6. Sauberes Herunterfahren & Neustarten ⚠️ WICHTIG

**Niemals einfach den Stecker ziehen.** Genau das hat eine SD-Karte zerstört: Wird
der Strom getrennt, während die Karte schreibt, kann das Dateisystem (oder die
Karte) beschädigt werden.

**Herunterfahren (vor dem Stromtrennen IMMER):**
```
sudo poweroff
```
Dann **warten, bis die grüne LED komplett aus ist** – erst danach den Stecker
ziehen.

**Neustarten (ohne Stromtrennen):**
```
sudo reboot
```

**Merksätze für den Dauerbetrieb:**
- Strom nur über das **Original-Netzteil**, direkt in die Wandsteckdose (kein
  USB-Hub, keine Verlängerung) – Unterspannung kann ebenfalls die Karte killen.
- Vor jedem Umstecken/Transport: `sudo poweroff`, LED-aus abwarten, dann Stecker.

---

## 7. Troubleshooting (die Fehler, die schon mal auftraten)

**`Error 1033` (Cloudflare Tunnel error)**
Tunnel ist nicht verbunden. Prüfen:
```
sudo systemctl status cloudflared
sudo journalctl -u cloudflared -n 30 --no-pager
```
Häufige Ursache: eine zweite, von Hand gestartete Tunnel-Instanz kollidiert mit dem
Dienst. Beheben:
```
sudo pkill -f "cloudflared tunnel run"
sudo systemctl restart cloudflared
```
„Registered tunnel connection" im Log = Tunnel steht.

**`Error 502` (Bad gateway)**
Tunnel steht, aber die App antwortet nicht auf Port 8500. Prüfen:
```
sudo systemctl status ragnarok
sudo journalctl -u ragnarok -n 40 --no-pager
```

**`error: missing secrets: LINKTAP_...`**
Die `.env` fehlt im Projektordner. Vom Mac nachschieben:
```
scp ~/TRI/Development/git/pidgeon-ragnarok/.env ragnarok@ragnarok.local:~/pidgeon-ragnarok/.env
```
Dann: `sudo systemctl restart ragnarok`

**App startet nicht / `config.yaml not found`**
```
ls -la ~/pidgeon-ragnarok/config.yaml
cp ~/config.yaml ~/pidgeon-ragnarok/config.yaml   # falls sie nur im Home liegt
sudo systemctl restart ragnarok
```

**SSH: „REMOTE HOST IDENTIFICATION HAS CHANGED"**
Nach Neu-Flash normal. Am Mac:
```
ssh-keygen -R ragnarok.local
```

**Grüne LED konstant an / kein Boot / Pi nicht im Netz**
Wahrscheinlich SD-Karte defekt oder Dateisystem beschädigt. Karte am Mac mit
`diskutil list` prüfen (taucht sie als externes Laufwerk auf?). Im Zweifel: neue
**Marken**-Karte (Samsung/SanDisk High Endurance) flashen. Wird die Karte heiß,
ist sie hinüber – entsorgen.

---

## 8. Architektur in einem Satz

Kameras (Opal-WLAN) → Pi pollt Bewegung via `reolink-aio` → Bridge-Logik
(Entprellung/Cooldown/Zeitfenster) → LinkTap-Ventil über das offizielle API.
Fernzugriff: `cloudflared`-Tunnel `valhalla` → `ragnarok.pidgeon-ragnarok.net`,
abgesichert durch Cloudflare Access (nur Marc + Frau). Beides läuft als
systemd-Dienst und startet automatisch beim Boot.
