# Raziskava UX za MF-CLI / MF Workstation

**Datum:** 22. 11. 2026  
**Namen:** primerjati izbrane pristope Open WebUI, Bionic, Jan, LM Studio, Msty, LibreChat, AnythingLLM in GPT4All z dejansko kodo MF Workstation ter izločiti le pristope, ki koristijo lokalnemu delovnemu okolju.  
**Obseg:** samo pregled in priporočila. Aplikacijska koda, konfiguracija in uporabniški podatki niso bili spreminjani. Testi, namestitve drugih aplikacij in uporabniško testiranje niso bili izvedeni.

## Povzetek

MF Workstation je lokalno delovno okolje za model, izvajanje nalog in pregled rezultatov, ne klepetalnik, ki bi moral prevzeti komercialne vzorce organizacije pogovorov, sodelovanja ekip ali upravljanja računov. Primerjava je koristna samo tam, kjer izboljša delo v tej delavnici.

Iz pregleda so za MF uporabne tri ugotovitve:

1. Ohraniti zgoščen pretok odgovora z omejenim predogledom ter možnostjo ogleda celotnega poteka.
2. Pri dolgih sejah odložiti izris starejših sporočil, da GUI ne ustvarja vseh kartic naenkrat.
3. Veščine prikazovati kot kratek katalog opisov, celotna navodila pa nalagati šele ob uporabi; veščina poda metodo, orodje pa dejansko zmožnost.

Ostali vzorci, zlasti komercialno usmerjeno iskanje in razvrščanje klepetov, ekipe, deljenje, RAG zbirke, primerjave odgovorov ter upravljanje uporabnikov, niso priporočila za MF Workstation. Ne predlaga se zamenjave obstoječega backend-a ali modelnega konfiguratorja.

## Kaj je MF Workstation danes

### Dejanska struktura

Vir je v `/home/blob/mf-cli`. Imenika ni v Git repozitoriju, zato veja in HEAD SHA nista na voljo. Strukturo potrjujeta obstoječa [README.md](/home/blob/mf-cli/README.md) in [docs/STATUS.md](/home/blob/mf-cli/docs/STATUS.md).

```mermaid
flowchart LR
    U[Uporabnik] --> GUI[MF-CLI GUI<br/>PySide6]
    GUI -->|QProcess + JSON Lines v1<br/>stdin/stdout| RT[Zasebni izvajalnik<br/>local_agent]
    RT -->|HTTP API| L[llama.cpp router<br/>127.0.0.1:11434]
    RT --> S[Seje, nastavitve,<br/>strnjevanje in veščine]
    RT --> T[Orodja za datoteke,<br/>Git, ukaze in HTTP]
    RT -->|stdio MCP| W[DuckDuckGo MCP<br/>iskanje in branje strani]
    C[Modelni konfigurator] -->|modeli in profili| L
    C --> P[models.ini in profil<br/>strnjevanja]
    GUI -->|odpre samostojno| C
```

GUI je razdeljen na tri prilagodljive dele. Levo so delovna mapa, nove in nedavne seje, iskanje veščin in hitri ukazi. Na sredini so izbrani model, pogovor, stanje opravila ter vnos. Desni panel vsebuje statusne kartice, klice orodij, dejanski proračun konteksta, nastavitve strnjevanja, sistemski prompt in bližnjice do diagnostike ter konfiguratorja. To izhaja iz `_setup_ui`, `_left_panel`, `_conversation_panel` in `_system_panel` v [main_window.py](/home/blob/mf-cli/mf_cli_gui/main_window.py:156).

Zasebni izvajalnik teče kot ločen proces in uporablja asinhrone naloge. Protokol JSON Lines prenaša dogodke o stanju, generiranju, orodjih, sejah in napakah. Backend kliče lokalni llama.cpp router prek HTTP; spletna orodja se povežejo prek samostojno nastavljene MCP povezave DuckDuckGo. Konfigurator je ločena aplikacija in ga GUI zna odpreti. Pregled povezav je opisan tudi v [docs/STATUS.md](/home/blob/mf-cli/docs/STATUS.md).

**Tehnologije:** aplikacija in izvajalnik sta v Pythonu; GUI uporablja PySide6, izvajalnik pa med drugim `httpx`, uradni Python MCP SDK, PyYAML in `jsonschema`. Zasnova je namizna: Qt GUI se zažene ločeno od zasebnega izvajalnika, ne kot spletna aplikacija. [requirements.in](/home/blob/mf-cli/requirements.in), [mf_cli_gui/__main__.py](/home/blob/mf-cli/mf_cli_gui/__main__.py), [README.md](/home/blob/mf-cli/README.md)

### Funkcije, ki jih koda že vsebuje

| Področje | Trenutno stanje in dokaz |
|---|---|
| Modeli | Izbira modela iz seznama lokalnega routerja. GUI kaže alias in stanje, kot so naložen, na disku, nalaganje ali speči. Pri izbiri backend opravi preverjanje klicev orodij. Podatki se iz API-ja trenutno skrčijo na ime in status; ocene RAM-a, družina, kvantizacija in opis modela niso del tega seznama. [main_window.py](/home/blob/mf-cli/mf_cli_gui/main_window.py:838), [gui_protocol.py](/home/blob/mf-cli/local_agent/gui_protocol.py:190) |
| Seje in zgodovina | Ustvarjanje, nadaljevanje, preimenovanje ter seznam nedavnih sej. Vsebina seje vključuje uporabnikova sporočila, odgovore in rezultate klicev orodij. Ob odprtju se trenutno v GUI ustvarijo kartice za vsa shranjena sporočila. Ni iskanja po besedilu vseh sej ali projektnega razvrščanja. [session.py](/home/blob/mf-cli/local_agent/session.py:61), [main_window.py](/home/blob/mf-cli/mf_cli_gui/main_window.py:906), [main_window.py](/home/blob/mf-cli/mf_cli_gui/main_window.py:1672) |
| Streaming in prikaz | Tok besedila se zbira in izrisuje v paketih na 150 ms. Med generiranjem in po njem kartica prikaže zadnjih največ 16 vrstic oziroma 4.000 znakov. Celotno besedilo ostane v seji; »Pokaži vse« sestavi celoten vidni potek naloge skupaj s pripadajočimi podrobnostmi orodij. [components.py](/home/blob/mf-cli/mf_cli_gui/components.py:20), [main_window.py](/home/blob/mf-cli/mf_cli_gui/main_window.py:1834), [main_window.py](/home/blob/mf-cli/mf_cli_gui/main_window.py:1778) |
| Orodja | Na voljo so iskanje in branje datotek, zapisovanje in popravljanje besedila z diffom, Git diff, izvajanje ukazov, lupina, HTTP in spletna orodja. Kartice orodij kažejo ime, status, trajanje, argumente ter skrajšan izhod; celoten izhod je mogoče kopirati. [tools.py](/home/blob/mf-cli/local_agent/tools.py:117), [components.py](/home/blob/mf-cli/mf_cli_gui/components.py:407) |
| Splet | DuckDuckGo MCP deluje neodvisno od Cline ali drugega odjemalca. V GUI je status spletnih orodij, rezultat spletnega klica pa gre skozi kartico orodja. Trenutni pregled kode ne kaže ločene zbirke citiranih virov z naslovi in povezavami za pregled po odgovoru. [web.py](/home/blob/mf-cli/local_agent/web.py:12), [main_window.py](/home/blob/mf-cli/mf_cli_gui/main_window.py:529) |
| Veščine | Devet osnovnih veščin in samostojna dodatna knjižnica, ki je v zadnjem lokalnem popisu štela 319 veščin. GUI išče v knjižnici; model vidi katalog in celotno vsebino naloži šele ob uporabi. To je dobro zasnovano postopno razkrivanje in naj ostane. [tools.py](/home/blob/mf-cli/local_agent/tools.py:51), [tools.py](/home/blob/mf-cli/local_agent/tools.py:68), [tools.py](/home/blob/mf-cli/local_agent/tools.py:95), [docs/STATUS.md](/home/blob/mf-cli/docs/STATUS.md) |
| Kontekst in strnjevanje | Prikaz dejanske porabe konteksta, preostale rezerve, nastavljiv prag v odstotkih za model, ročno in samodejno strnjevanje. Strnjevanje preveri, ali povzetek res sprosti prostor, in ohrani zgodovino seje. [main_window.py](/home/blob/mf-cli/mf_cli_gui/main_window.py:578), [compaction.py](/home/blob/mf-cli/local_agent/compaction.py:22), [compaction.py](/home/blob/mf-cli/local_agent/compaction.py:108) |
| Vmesnik | Bližnjice, ukazna paleta, predlogi ukazov, prilagodljive širine plošč, skrit desni panel pri ozkem oknu in nastavitev pisave 10–16 pt. Ukazna paleta trenutno izbira samo podprte MF-CLI ukaze, ne išče po zgodovini, modelih ali veščinah. [main_window.py](/home/blob/mf-cli/mf_cli_gui/main_window.py:164), [main_window.py](/home/blob/mf-cli/mf_cli_gui/main_window.py:702), [components.py](/home/blob/mf-cli/mf_cli_gui/components.py:174) |
| Napake in zaustavitev | GUI ima diagnostiko, stanje izvajalnika, povezave in modela, opozorila ob napakah ter gumb za prekinitev. Obnovitev seje ne ponovi samodejno negotovega klica orodja. [main_window.py](/home/blob/mf-cli/mf_cli_gui/main_window.py:1215), [session.py](/home/blob/mf-cli/local_agent/session.py:79) |

**Pomembna tehnična omejitev:** izris celotne seje trenutno gre po vseh shranjenih sporočilih in ustvari Qt kartico za vsako. To je konkretno mesto za optimizacijo pri zelo dolgih sejah. Gre za sklep iz načina izrisa, ne za izmerjeno hitrostno napako. Ne priporočam hitrejšega izrisovanja vsakega tokena; obstoječe združevanje in 16-vrstični predogled sta primerna. [main_window.py](/home/blob/mf-cli/mf_cli_gui/main_window.py:1688), [main_window.py](/home/blob/mf-cli/mf_cli_gui/main_window.py:1701)

## Primerjava ponudnikov

### Open WebUI

Open WebUI je spletno okolje, ki združuje pogovore, modele, znanje, orodja in veščine. Njegove funkcije zgodovine, iskanja, map in projektnih filtrov so zasnovane okoli upravljanja številnih klepetov. Za MF jih beležimo kot primer komercialno usmerjenega klepetalnega vmesnika, ne kot cilj. Katalog veščin pa potrjuje vzorec kratkega opisa in nalaganja vsebine po potrebi, ki ga MF že uporablja. [History & Search](https://docs.openwebui.com/features/chat-conversations/chat-features/history-search/), [Folders & Projects](https://docs.openwebui.com/features/chat-conversations/chat-features/conversation-organization/), [Skills](https://docs.openwebui.com/features/workspace/skills/)

### Bionic

Za primerjavo je uporabljen trenutni projekt [`bionic-gpt/bionic-gpt`](https://github.com/bionic-gpt/bionic-gpt), ki se zdaj predstavlja kot samostojno gostovana platforma z agentnim izvajalnikom, projekti, virtualnim datotečnim sistemom, orodji, veščinami in ustvarjenimi artefakti. Bionic projekte uporablja kot stalni dom za povezane pogovore, navodila, priponke in zgodovino; opravilo dobi svoje delovno okolje z datotekami, orodji in kontekstom. [Projects](https://bionic-gpt.com/product/projects/), [The Agent](https://bionic-gpt.com/product/agent/), [Skills](https://bionic-gpt.com/architect-course/ai-computer/skills/)

**Za MF:** uporabna je zgolj jasna razlika med veščino kot ponovljivo metodo in orodjem kot izvršljivo zmožnostjo ter postopno nalaganje navodil. Bionicova organizacija projektov, artefaktov, ekip in izvajalnega okolja je drug produktni obseg, ne cilj MF Workstation. [Skills](https://bionic-gpt.com/architect-course/ai-computer/skills/)

### Jan

Jan je namizni lokalni modelni odjemalec. Modelom doda oceno »Fits / May be slow / Won’t fit«, Projects pa povežejo pogovore, pomočnika in skupne datoteke. V dokumentaciji je tudi upravljanje MCP strežnikov. [Model Management](https://docs.jan.ai/desktop/manage-models), [Projects](https://docs.jan.ai/desktop/projects), [MCP](https://docs.jan.ai/desktop/mcp)

**Za MF:** ocene »fit« in projektni pogledi so priročni za splošnega namiznega klepetalnika, vendar ne sodijo med dogovorjene izboljšave Workstationa. Modelne profile že upravlja ločen konfigurator.

### LM Studio

LM Studio ločuje izbiro in nalaganje modelov, parametre nalaganja, strežnik in klepete. Njegov CLI pred nalaganjem zna oceniti pomnilnik ter nastaviti kontekst, GPU odmik in čas mirovanja; v nastavitvah ima tudi privzete parametre na model. [lms load](https://lmstudio.ai/docs/cli/local-models/load), [Per-model Defaults](https://lmstudio.ai/docs/app/advanced/per-model), [Idle TTL and Auto-Evict](https://lmstudio.ai/docs/developer/core/ttl-and-auto-evict)

**Za MF:** prednalagalne ocene pomnilnika in TTL so del upravljanja modela. Za sedanjo nalogo so informativne, ne predlagane spremembe GUI-ja; nalaganje modelov ostane v konfiguratorju.

### Msty Studio

Msty Studio poudarja organizacijo pogovorov, delovne prostore, MCP toolsete in veje odgovorov. Pred shranjevanjem povezave MCP je mogoče preveriti, ali strežnik in orodja delujejo. Uporabnik lahko odgovor nadaljuje, ponovno ustvari ali popravi kot novo vejo, pri čemer izvirnik ostane ohranjen. [Conversations](https://docs.msty.ai/studio/v3/conversations), [MCP tools](https://docs.msty.ai/studio/v3/toolbox/tools), [Responses and branches](https://docs.msty.ai/studio/v3/conversations/responses-and-branches)

**Za MF:** veje odgovorov in upravljanje toolsetov so uporabniški vzorci za pogovorne aplikacije, vendar niso del tega predloga za Workstation.

### LibreChat

LibreChatov iskalni seznam v polju za vnos združi priponke, orodja, veščine in MCP strežnike; aktivne možnosti se pokažejo kot oznake ob vnosu. Pri večjem številu agentnih orodij uporablja tudi odloženo iskanje po katalogu, namesto da bi v vsak poziv vključil vse opise. [Message Composer](https://www.librechat.ai/docs/features/composer), [Agents](https://www.librechat.ai/docs/features/agents), [MCP](https://www.librechat.ai/docs/features/mcp)

**Za MF:** odloženo iskanje po zelo velikem katalogu orodij je lahko pomembno, če se katalog razširi. Trenutno osnovna orodja ostanejo neposredno dostopna; iz tega ne nastaja nova UI funkcija.

### AnythingLLM

AnythingLLM omogoča popravek uporabnikovega sporočila in ponovni izračun nadaljnjega pogovora. Njegov namizni MCP pregled kaže stanja strežnikov, napake ter ukaze za osvežitev, zagon in ustavitev. [Chat UI](https://docs.anythingllm.com/chat-ui), [MCP on Desktop](https://docs.anythingllm.com/mcp-compatibility/desktop)

**Za MF:** popravljanje in ponavljanje sporočil je značilnost klepetalnika. Ni med potrjenimi cilji te raziskave.

### GPT4All

GPT4Allov LocalDocs lokalno indeksira izbrano mapo, med odgovorom pa pokaže uporabljene datoteke pod »Sources«. [LocalDocs](https://docs.gpt4all.io/gpt4all_desktop/localdocs.html)

**Za MF:** lokalne dokumentne zbirke in RAG so dodaten produktni sloj. Ne sodijo v dogovorjene izboljšave; MF že dela neposredno z delovno mapo in orodji za datoteke.

## Ugotovitve, ki so uporabne za MF Workstation

| Ugotovitev | Trenutno stanje v MF | Usmeritev |
|---|---|---|
| Zgoščen prikaz pretočnega odgovora | Besedilo se izrisuje v paketih na 150 ms; predogled prikazuje največ 16 vrstic oziroma 4.000 znakov; celotna vsebina in klici orodij ostanejo dostopni. | Ohraniti ta način. Pri izboljšavah ne vračati izpisa vsakega tokena v glavni GUI. |
| Odloženi izris stare zgodovine | Ob odprtju seje GUI ustvari gradnik za vsako shranjeno sporočilo. | Dolge seje nalagati postopoma: najprej zadnji del, starejša sporočila dodati ob pomiku ali zahtevi. Zgodovina mora ostati nedotaknjena. |
| Veščine kot postopno naloženo znanje | Osnovni katalog in iskanje knjižnice že obstajata; polna veščina se prebere šele prek orodja ob uporabi. | Ohraniti ločitev: veščina opisuje metodo, orodje izvede dejanje. V poziv naj ne gredo celotne vsebine vseh veščin. |

To so predlogi za delovno okolje. Funkcije za organizacijo klepetov, ekipno sodelovanje, račune, deljenje, obsežne zbirke znanja, izbiro komercialnih agentov in primerjavo odgovorov so iz te smeri izločene.

## Načela oblikovanja, primerna za MF

- **Pretok naj ostane zgoščen.** Ohraniti združevanje in 16-vrstični predogled; poln odgovor naj ostane dosegljiv na zahtevo.
- **Zgodovina naj se izrisuje postopoma.** Vsebina lahko ostane shranjena v celoti, GUI pa naj ustvarja samo trenutno potreben del.
- **Veščina ni orodje.** Veščina poda ponovljivo metodo. Orodje omogoča dejanje. Celotno veščino nalagati po potrebi.
- **Workstation je delovni prostor.** Raziskava ne zahteva posnemanja klepetalnih funkcij drugih ponudnikov.

## Metoda in omejitve

Lokalni del temelji na statičnem pregledu `/home/blob/mf-cli`, predvsem `mf_cli_gui/main_window.py`, `mf_cli_gui/components.py`, `local_agent/gui_protocol.py`, `local_agent/tools.py`, `local_agent/session.py`, `local_agent/compaction.py`, `local_agent/web.py`, `README.md` in `docs/STATUS.md`. Dokumentacija ponudnikov je bila preverjena na uradnih straneh in repozitorijih 22. 11. 2026. Viri so povezani pri posameznih primerjavah.

Repozitorij MF-CLI nima Git metapodatkov. Testni imenik obstaja, vendar testi niso bili pognani. Aplikacija ni bila zagnana za vizualni preizkus; poročilo zato ugotavlja, kaj koda izvede, ne pa potrjene kakovosti delovanja na zaslonu ali odzivnosti pri dejanskem dolgem pogovoru. Raziskava ne vključuje intervjujev ali meritev uporabniške izkušnje. Ponudniki hitro spreminjajo funkcije, zato so sklepi vezani na navedeni datum.

## Zaključna ocena

Backend MF-CLI je dovolj povezan, da podpira GUI: ločen izvajalnik komunicira z namiznim vmesnikom prek dogodkov, upravlja seje in orodja ter se povezuje z lokalnim llama.cpp. GUI že ima tri delovne panele, pregled stanja, rezultate orodij, kontekst in strnjevanje. Za to usmeritev izstopa ena konkretna tehnična priložnost: vse shranjene kartice se trenutno izrišejo ob odprtju seje. Pretok odgovora je že zgoščen, vzorec postopnega nalaganja veščin pa je že prisoten.

**Najmanjši smiseln naslednji korak:** če se nadaljuje GUI delo, naj bo obseg omejen na odloženi izris stare zgodovine. Zgoščen pretok in postopno nalaganje veščin sta že prisotna ter ju je smiselno ohraniti. Druge funkcije iz primerjanih komercialnih aplikacij niso del dogovorjenega cilja.
