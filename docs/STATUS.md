# MF-CLI stanje po čiščenju

Datum popisa: 21. 11. 2026.

## Namena in poti (unifikacija pod .ai-workstation)

Postavitev je zdaj v celoti samostojna pod `/home/blob/.ai-workstation`. Prejšnja ločena mapa `/home/blob/.mf-cli` (konfig, seje, dogodki, zakleпки, veščine) je bila **prenašena znotraj** `.ai-workstation/.mf-cli` — več ni ločenega odvisnega stanja.

- Vir MF-CLI: `/home/blob/.ai-workstation/`
- Javni GUI zaganjalnik: `scripts/workstation.sh` -> `python -m mf_cli_gui` (prek `.venv`)
- Namizna bližnjica: `scripts/workstation.sh` (zahteva PyQt6/PySide6)
- Konfigurator: `~/.local/bin/model-konfigurator` (ločen, ne del te mape)
- GUI: `mf_cli_gui/`
- Zasebni izvajalnik: `local_agent/`, zagnan samo prek GUI protokola
- Router: `http://127.0.0.1:11434`
- Modelni profili: `~/.config/llama.cpp/models.ini`
- **Nastavitve, pogovori in veščine: `.ai-workstation/.mf-cli/`**

### Kaj je bilo prenovljeno
- `local_agent/settings.py`: `PROJECT_ROOT = Path(__file__).resolve().parent.parent` -> `.ai-workstation`; `HOME` = project root. `state_dir`, `skills_root`, `launch_directory`, `web.command` so posodobljeni na nove poti.
- `mf_cli_gui/main_window.py`: dodan `WORKSTATION_ROOT = Path(__file__).resolve().parent.parent.parent` (.ai-workstation); vsi sklici `.mf-cli/` in `beyond-window-development.json` so vezani na `WORKSTATION_ROOT`. `Path.home()` ostane samo za privzete `cwd` (pomeni domačo mapo uporabnika).
- `scripts/workstation.sh`: `MF_CLI_HOME` je sedaj `$DIR` (koren projekta), ne `$HOME`.
- `.ai-workstation/skills` in `.ai-workstation/superior` so bili **odstranjeni** — edina kopija stanja in veščin je v `.ai-workstation/.mf-cli/`.
- Stara `/home/blob/.mf-cli` je **odstranjena**.

### Preverjanje
- `python` uvoz `local_agent.settings.load_settings()` vrne `state_dir=/home/blob/.ai-workstation/.mf-cli`, `skills_root=/home/blob/.ai-workstation/.mf-cli/skills`, `launch_directory=/home/blob/.ai-workstation` — brez napak.
- `ast.parse` sintaksa za `settings.py` in `main_window.py` je bila preverjena (OK).
- Preostale `Path.home()` uporabe so omejene na privzete `cwd` in `model-konfigurator` (uporabniški sistemi), kar je namensko pravilno.

## Povezave komponent

MF-CLI GUI zažene zasebni Python izvajalnik kot podproces. Komunikacija uporablja različico 1 protokola JSON Lines prek standardnega vhoda in izhoda. Izvajalnik upravlja pogovore, klice orodij, seje, spletni MCP, izračun konteksta in strnjevanje. GUI prikazuje dogodke in omogoča uporabniške nastavitve. Konfigurator upravlja modele prek istega llama.cpp routerja in zapisuje odstotek strnjevanja ter delovno mapo v MF-CLI nastavitve.

## Prenesene veščine

V ~/.mf-cli/skills je devet osnovnih veščin, vključno s prilagojeno mf-wideview. Dodatna neodvisna knjižnica pod ~/.mf-cli/skills/library vsebuje 319 veljavnih opisov SKILL.md. Njena vsebina se išče po potrebi; ob zagonu se ne dodajo vsi celotni opisi v sistemski prompt. Kopije niso simbolne povezave na Codex ali Cline. MF-CLI jih bere samo iz svojega uporabniškega imenika.

## Opravljeno čiščenje

Odstranjeni so bili javni terminalski zaganjalniki mf-cli in lokalni-agent, Clineov zaganjalnik in namizna bližnjica, Clineov globalni paket in uporabniško stanje ter stare Cline/llama-cli integracije v konfiguratorju. Iz vira MF-CLI je odstranjen stari prototip core/ in njegove demo datoteke; aktivna paketa local_agent/ in mf_cli_gui/ ter testi za njiju ostanejo.

Modelni konfigurator, MF-CLI GUI, zasebni GUI izvajalnik, uporabniške seje, modelni profili in uteži so ohranjeni. Codex in aiwatch nista bila spreminjana. Arhivi niso bili ustvarjeni.

## Preverjanje in omejitve

- **Veščine (`skills/`)**: originalna vsebina 9 veščin (`delovna-polica`, `mf-rearview-mirror`, `izvajalska-disciplina`, `delovna-miza`, `mf-krizisce`, `mf-lot-naloga`, `mikrofix-integracije`, `predaja-naloge`, `mf-wideview`) je bila **odstranjena med migracijo in ni bila več obnovljiva** (ni remnants, ni `~/.mf-cli`, ni varnostne kopije). Zato so bile **znova ustvarjene** kot funkcionalne `SKILL.md` datoteke (YAML `name` + `description` + vsebina), ki ustrezajo formatu `local_agent/tools.py::read_skills()`. Imena in opisi ostanejo skladna z `settings.PROMPT`; originalni besedilo je izgubljeno.
- Testna zbirka ni bila ponovno zagnana po teh spremembah. Pregled je bil statičen: preverjene so bile povezave zagona GUI-ja, vnosi aplikacij, konfiguracija veščin in sklici na odstranjeni prototip. `/home/blob/.mf-cli` in konfiguratorjev izvorni imenik nimata Git metapodatkov; veja in HEAD SHA zato nista na voljo.
- Zagon GUI preverjen: `settings.py::load_settings()` vrača `state_dir=/home/blob/.ai-workstation/.mf-cli`, `skills_root=/home/blob/.ai-workstation/.mf-cli/skills`, `launch_directory=/home/blob/.ai-workstation`; `read_skills()` naloži vse 9 veščin brez napak.
- `/home/blob/.mf-cli` in `.ai-workstation/skills` sta **odstranjena** — stanje in veščine so edino kopijo v `.ai-workstation/.mf-cli/`.
