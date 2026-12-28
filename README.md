# MikroFIX MF-CLI GUI

MF-CLI je samostojna namizna pomočnikova aplikacija za lokalni llama.cpp. Uporabnik jo zažene z ukazom **mf-cli-gui** ali bližnjico **MikroFIX MF-CLI**. Model upravlja konfigurator, ki ostane ločena aplikacija.

## Zgradba

- mf_cli_gui/ vsebuje PySide6 namizni vmesnik.
- local_agent/ vsebuje pogovorni izvajalnik, klice orodij, seje, preverjanje konteksta in samodejno strnjevanje.
- Izvajalnik je zaseben podproces, ki ga zažene GUI prek različice 1 JSON Lines protokola na standardnem vhodu in izhodu. Ni javni terminalski CLI.
- GUI in izvajalnik uporabljata lokalni llama.cpp router na http://127.0.0.1:11434.
- Spletno iskanje in branje uporabljata lokalni SearXNG in Lynx.
- Modelni profili so v ~/.config/llama.cpp/models.ini; MF-CLI nastavitve in seje so v ~/.mf-cli/.

GUI uporablja PySide6 iz /home/blob/work/.venvs/mikrofix-py313. Zasebni izvajalnik uporablja Python okolje v /home/blob/.local/share/mf-cli/.venv. Pogovorna zgodovina in rezultati orodij se shranjujejo v uporabniške seje MF-CLI. Diagnostični dogodki ne beležijo pozivov ali izhodov orodij.

## Uporaba

Novo sejo začneš v domači ali izbrani delovni mapi. Shranjene pogovore nadaljuješ prek seznama sej. Če shranjena mapa manjka, lahko izbereš drugo in nadaljuješ isti pogovor. Vse seje uporabljajo model, naložen prek konfiguratorja, in skupni sistemski prompt, ki ga spremeniš z gumbom **Uredi sistemski prompt**. Prag samodejnega strnjevanja je izražen v odstotkih konteksta modela.

Odgovori se prikažejo v pogovoru. Desni panel prikazuje stanje, klice orodij, njihove argumente in izhode; predogled izhoda je kratek, celoten rezultat ostane dosegljiv. GUI združuje pretočne dogodke, da ne izrisuje vsakega posameznega koščka posebej. Orodja izvajajo ukaze in spremembe datotek z dovoljenji uporabniškega računa. Izvedeni klici in rezultati se shranijo v sejo.

Ob odprtju seje GUI prikaže zadnjih 20 uporabniških opravil. Starejši del se prikaže na zahtevo z gumbom »Naloži starejša sporočila«; nalaga se po celih opravilih, celotna zgodovina pa ostane shranjena.

## Orodja in veščine

Orodja vključujejo pregled in iskanje datotek, branje, zapis in popravljanje besedila, pregled Git razlik, izvajanje programa z argumenti, lupino, HTTP GET ter spletno iskanje in branje strani. Rezultati vsebujejo dejansko izhodno kodo, časovno omejitev in stanje ukaza.

Osnovne veščine so v `~/.mf-cli/skills`, dodatna knjižnica pa v `~/.mf-cli/skills/library`. Model poišče veščino z `search_skills` in odpre celotno vsebino z `skills`. Projektni pomnilnik in Token Optimizer sta na voljo v običajnih sejah. Način `/plan` omogoča branje in splet.

## Ohranjene uporabniške aplikacije

Javni zaganjalnik MF-CLI je mf-cli-gui. Modelni konfigurator ostane na voljo z ukazom model-konfigurator. Notranji izvajalnik je dosegljiv samo GUI-ju. Codex ostaja ločen in ga MF-CLI ne spreminja. Stari terminalski prototip in javna ukaza mf-cli ter lokalni-agent sta odstranjena.

Nastavitve in seje ostajajo pod ~/.mf-cli; modelne uteži in profil llama.cpp se pri čiščenju aplikacij nista spreminjala.
