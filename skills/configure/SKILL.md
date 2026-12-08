---
name: configure
description: |
  Interactively view and change PROJECT-HUB settings in ~/.project-hub/config.yaml.
  Use ONLY for project-hub configuration — NOT for mm-dev-toolkit, storyforge, or other
  plugin settings.
  Use when: (1) User says "Hub konfigurieren", "Hub-Einstellungen ändern", "project-hub config",
  "meinen Namen im Hub ändern", "Sprache im Hub ändern", "docs-Pfad ändern",
  (2) User explicitly invokes `/project-hub:configure`,
  (3) Context is clearly about changing project-hub settings.
  Do NOT trigger on bare "konfigurieren" / "configure" / "Einstellungen" — defer to
  the specific plugin the user is talking about.
model: claude-haiku-4-5
user-invocable: true
---

# Configure

View and update project-hub settings interactively.

## Workflow

### 1. Read Current Config

```bash
cat ~/.project-hub/config.yaml
```

If file not found:
```
Config-Datei nicht gefunden unter ~/.project-hub/config.yaml
Bitte zuerst `/project-hub:setup` ausführen.
```
**STOP**.

### 2. Parse and Display Current Values

Show the user their current settings before asking what to change:

```
## Project Hub — Aktuelle Einstellungen

| Setting | Aktueller Wert |
|---------|---------------|
| Name | [user.name] |
| E-Mail | [user.email] |
| Organisation | [user.organization] |
| Docs-Pfad | [docs_root] |
| Datenbank-Pfad | [db_path] |
| Sprache | [default_language] (de = Deutsch, en = Englisch) |
| E-Mail-Ton | [communication.default_tone] |
| E-Mail-Signatur | [erste Zeile der Signatur oder "nicht gesetzt"] |
```

### 3. Ask What to Change

Use `AskUserQuestion` to pick which setting to update. Offer these options:

- **Name** — Dein Name für Kommunikations-Drafts
- **E-Mail** — Deine E-Mail-Adresse
- **Organisation** — Deine Firma / Organisation
- **Docs-Pfad** — Wo Projekt-Dokumente gespeichert werden (`docs_root`)
- **Datenbank-Pfad** — SQLite-Datei (lokal oder Netzwerk-Share für Team-Nutzung) (`db_path`)
- **Sprache** — Standard-Sprache für generierte Texte (de / en)
- **E-Mail-Signatur** — Signatur für E-Mail-Drafts
- **E-Mail-Ton** — Ton für E-Mail-Drafts (professional / friendly / formal)
- **Projekttypen verwalten** — Eigene Projekttypen ansehen, erstellen oder löschen

### 4. Collect New Value

Ask the user for the new value. Show the current value for reference:

```
Aktuell: "[current value]"
Neuer Wert:
```

**Validation:**
- `user.email`: must contain `@`
- `docs_root`: accept `~`-paths, do NOT expand them (keep as-is in YAML)
- `db_path`: accept any path including `~` and network paths; do NOT expand `~` in YAML.
  **Before writing**, check the new path against two categories (do NOT treat them the same).
  Run this check immediately after the user enters the value — before proceeding to Step 5:
  - **Cloud-sync folder** (contains `Dropbox`, `OneDrive`, `Google Drive`, `My Drive`,
    `iCloud`, `Mobile Documents` — the latter two catch macOS iCloud Drive's real path,
    `~/Library/Mobile Documents/...`, which doesn't contain the literal word "iCloud"):
    Show this warning and ask for explicit confirmation via `AskUserQuestion` before writing:
    ```
    🛑  Cloud-Sync-Pfad erkannt.
    Dropbox/OneDrive/Google Drive & Co. synchronisieren per Datei-Kopie, nicht per
    Datei-Sperre — im WAL-Modus können .db/-wal/-shm dabei mitten im Schreibvorgang
    kopiert werden und unabhängig voneinander divergieren. Das führt zu STILLER
    DATENKORRUPTION, nicht zu einem SQLITE_BUSY-Fehler — der automatische Retry
    hilft hier nicht, der Schaden ist bereits passiert.
    Empfehlung: lokalen Pfad oder einen echten Netzwerk-Share (NFS/Samba) nutzen.
    ```
    `AskUserQuestion` options:
    - **Trotzdem speichern** — Ich verstehe das Risiko und möchte diesen Pfad verwenden
    - **Anderen Pfad eingeben** — Pfad ändern (back to step 4)
    - **Abbrechen** — Einstellung nicht ändern (end skill)
    If the user selects "Anderen Pfad eingeben" → go back to step 4.
    If the user selects "Abbrechen" → end skill without writing.
    Only proceed to Step 5 if the user selected "Trotzdem speichern".
  - **Real network share** (contains `/mnt/`, `/media/`, `/Volumes/`, `/net/`):
    Show this info and ask for explicit confirmation via `AskUserQuestion` before writing:
    ```
    ⚠️  Netzwerk-Pfad erkannt. Hinweise für Team-Nutzung:
    - WAL-Modus ist aktiv (unterstützt mehrere gleichzeitige Leser).
    - Schreib-Konflikte werden automatisch mit Retry behandelt.
    - Alle Team-Mitglieder müssen denselben Pfad in ihrer config.yaml eintragen.
    - Echtzeit-Synchronisation und Konflikt-Erkennung sind in Phase 1 NICHT enthalten.
    ```
    `AskUserQuestion` options:
    - **Speichern** — Netzwerk-Pfad verwenden
    - **Anderen Pfad eingeben** — Pfad ändern (back to step 4)
    - **Abbrechen** — Einstellung nicht ändern (end skill)
    Only proceed to Step 5 if the user selected "Speichern".
- `default_language`: only `de` or `en` are valid
- `communication.default_tone`: only `professional`, `friendly`, or `formal`

If validation fails → show error and ask again.

### 5. Write Updated Config

Read the full config file, apply the change, write it back.

Use Python to preserve YAML structure. Detect platform first (see
`skills/setup/SKILL.md` Step 0). This script is multi-line — never pass it via
`-c "<script>"` (breaks under PowerShell); save it to a file (e.g.
`~/.project-hub/_configure_scratch.py`) using your own file-write capability,
substituting the literal new value directly into the file content when you
write it (do not rely on shell variable interpolation like `$NEW_VALUE` —
that's bash-specific and won't work under PowerShell, and is unnecessary
anyway once the value is written directly into the file). Then run it as a
plain file argument via the venv's Python — POSIX:
`~/.project-hub/venv/bin/python3 <path>`, Windows:
`& "$env:USERPROFILE\.project-hub\venv\Scripts\python.exe" <path>`:

```python
import yaml
from pathlib import Path

config_path = Path.home() / '.project-hub' / 'config.yaml'
content = config_path.read_text()

# Parse to verify structure
config = yaml.safe_load(content)

# Apply change (example for user.name — adjust per setting; substitute the actual
# new value here as a literal, not via a shell variable)
config['user']['name'] = 'NEW_VALUE_HERE'

# Write back — use yaml.dump only for the value line, preserve comments via regex
# Simple approach: use sed-like replacement to keep comments intact
config_path.write_text(yaml.dump(config, default_flow_style=False, allow_unicode=True))
print('OK')
```

**Note:** When writing, use `yaml.dump(config, default_flow_style=False, allow_unicode=True)` to preserve Unicode characters (Umlaute). Comments in the original file will be lost — that is acceptable.

### 6. Confirm Change

Print the confirmation:

```
✅ [Setting-Name] aktualisiert:
   [alter Wert] → [neuer Wert]
```

If the setting just changed was **Datenbank-Pfad** (`db_path`): Step 6 is the only place the
cloud-sync/network-share check actually runs — Step 4 only defines the two categories, it does
not run the check. Check the new value against those two categories now (the value has already
been written by Step 5) and, if either matched, append that exact warning block directly below
the ✅ line, in this same response.

Then continue to Step 8, which asks interactively whether to change another setting — do not also
print a separate static "Weitere Einstellung ändern? `/project-hub:configure`" hint here, that
question is Step 8's job.

### 7. Handle "Projekttypen verwalten"

If the user selected **Projekttypen verwalten**:

**7a. Load and display types**

Call `tool_list_project_types()` — the response is wrapped, `{"result": [...]}`; iterate
`response["result"]`, not the raw response object — and show a table:

```
## Projekttypen

| Typ | Quelle | Beschreibung |
|-----|--------|-------------|
| consulting | built-in | Client consulting project |
| hr-onboarding | custom | Employee HR processes |
```

**7b. Ask what to do**

Use `AskUserQuestion`:
- **Neuen Typ erstellen** → invoke `/project-hub:type-creator`
- **Typ löschen** → proceed to 7c
- **Zurück** → back to step 3

**7c. Delete a custom type**

- Ask user: "Welchen Typ möchtest du löschen?" (free text)
- Match the answer against the 7a list: an exact `name` first, otherwise a case-insensitive match
  on `name` or `label` (e.g. "HR Onboarding" → `hr-onboarding`). Use the matched `name` as
  `{name}` below; without a match, use the answer as typed.
- Check: call `tool_get_project_type(name)`. This response is also wrapped, `{"result": ... | null}`
  — read `response["result"]` (which is itself `None` for a nonexistent type, not the string
  `"null"` or a missing key).
  - `response["result"]` is `None` (no type with that name exists, or the name is not a slug) →
    show "Typ '{name}' nicht gefunden." If the 7a table lists a custom type of exactly that name
    and it is not a slug (lowercase letters, digits and hyphens, e.g. `hr-onboarding`), add:
    "Der Ordner dieses Typs heißt nicht wie ein Slug. Benenne ihn unter
    `~/.project-hub/project-types/` in einen Slug um (z. B. `hr-onboarding`), dann kann er
    gelesen und gelöscht werden." Then re-ask "Welchen Typ möchtest du löschen?" (loop back to
    the start of 7c's free-text prompt, not the 7b menu). Do **not** proceed to the confirmation dialog and do
    **not** call `tool_delete_project_type` — there is nothing to delete.
  - `response["result"]` is a dict with `source == "built-in"` → show error "Built-in Typen können
    nicht gelöscht werden" and re-ask "Welchen Typ möchtest du löschen?" (loop back to the start
    of 7c's free-text prompt, not the 7b menu).
  - Otherwise (a dict with `source == "custom"`) → proceed to confirm deletion below.
- Confirm deletion: "Typ '{name}' wirklich löschen? Diese Aktion kann nicht rückgängig gemacht werden."
  - Use `AskUserQuestion`: **Ja, löschen** / **Abbrechen**
- Call `tool_delete_project_type(name)` — **unlike the two calls above, this response is NOT
  wrapped** — the return value itself is directly
  `{"deleted": true, "name": ..., "restored_builtin": true|false}` or `{"error": ...}`, not
  `{"result": {...}}`. Confirm the result to the user accordingly:
  - `restored_builtin` is `true` → "Typ '{name}' gelöscht. Der eingebaute Typ '{name}' ist
    wieder aktiv."
  - `restored_builtin` is `false` → "Typ '{name}' gelöscht."
  - `error` → show the error text.
- Either way (deleted or cancelled at the Ja/Abbrechen step), continue to Step 8 afterward — same
  as the normal setting-change path.

### 8. Offer Another Change

After confirming, offer to change another setting:

Use `AskUserQuestion`:
- **Ja, weitere Einstellung ändern** → back to step 3
- **Nein, fertig** → end skill

## Settings Reference

| YAML-Key | Display-Name | Type | Valid Values |
|----------|-------------|------|-------------|
| `user.name` | Name | string | any |
| `user.email` | E-Mail | string | must contain `@` |
| `user.organization` | Organisation | string | any |
| `docs_root` | Docs-Pfad | path | any (keep `~` as-is) |
| `db_path` | Datenbank-Pfad | path | any (keep `~` as-is); network paths trigger team-use warning |
| `default_language` | Sprache | enum | `de`, `en` |
| `communication.default_tone` | E-Mail-Ton | enum | `professional`, `friendly`, `formal` |
| `communication.email_signature` | E-Mail-Signatur | multiline string | any |
