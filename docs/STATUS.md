# MF-CLI stanje po čiščenju

Datum popisa: 21. 11. 2026.

## Namenjena namestitev

Uporabniku sta namenjena MF-CLI GUI in modelni konfigurator. Codex ostaja ločena aplikacija. Cline in njegov zaganjalnik, paket, lokalne nastavitve ter Clineovi pretvorniki niso več del te postavitve.

- Vir MF-CLI: /home/blob/mf-cli/
- Javni GUI zaganjalnik: /home/blob/.local/bin/mf-cli-gui
- Namizna bližnjica: /home/blob/.local/share/applications/mf-cli-gui.desktop
- Konfigurator: /home/blob/.local/bin/model-konfigurator
- GUI: mf_cli_gui/
- Zasebni izvajalnik: local_agent/, zagnan samo prek GUI protokola
- Router: http://127.0.0.1:11434
- Modelni profili: ~/.config/llama.cpp/models.ini
- Nastavitve, pogovori in veščine: ~/.mf-cli/

## Povezave komponent

MF-CLI GUI zažene zasebni Python izvajalnik kot podproces. Komunikacija uporablja različico 1 protokola JSON Lines prek standardnega vhoda in izhoda. Izvajalnik upravlja pogovore, klice orodij, seje, spletni MCP, izračun konteksta in strnjevanje. GUI prikazuje dogodke in omogoča uporabniške nastavitve. Konfigurator upravlja modele prek istega llama.cpp routerja in zapisuje odstotek strnjevanja ter delovno mapo v MF-CLI nastavitve.

## Prenesene veščine

V ~/.mf-cli/skills je devet osnovnih veščin, vključno s prilagojeno mf-wideview. Dodatna neodvisna knjižnica pod ~/.mf-cli/skills/library vsebuje 319 veljavnih opisov SKILL.md. Njena vsebina se išče po potrebi; ob zagonu se ne dodajo vsi celotni opisi v sistemski prompt. Kopije niso simbolne povezave na Codex ali Cline. MF-CLI jih bere samo iz svojega uporabniškega imenika.

## Opravljeno čiščenje

Odstranjeni so bili javni terminalski zaganjalniki mf-cli in lokalni-agent, Clineov zaganjalnik in namizna bližnjica, Clineov globalni paket in uporabniško stanje ter stare Cline/llama-cli integracije v konfiguratorju. Iz vira MF-CLI je odstranjen stari prototip core/ in njegove demo datoteke; aktivna paketa local_agent/ in mf_cli_gui/ ter testi za njiju ostanejo.

Modelni konfigurator, MF-CLI GUI, zasebni GUI izvajalnik, uporabniške seje, modelni profili in uteži so ohranjeni. Codex in aiwatch nista bila spreminjana. Arhivi niso bili ustvarjeni.

## Preverjanje in omejitve

Po teh spremembah testna zbirka ni bila zagnana. Pregled je bil statičen: preverjene so bile povezave zagona GUI-ja, vnosi aplikacij, konfiguracija veščin in sklici na odstranjeni prototip. /home/blob/mf-cli in konfiguratorjev izvorni imenik nimata Git metapodatkov; veja in HEAD SHA zato nista na voljo.

Zgodovinski rezultati testov iz prejšnje dokumentacije niso dokaz za trenutno stanje po čiščenju.
