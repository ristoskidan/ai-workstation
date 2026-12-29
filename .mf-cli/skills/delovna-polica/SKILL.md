---
name: delovna-polica
description: "Univerzalna disciplina za delo z obstoječimi dokumenti, kodo, testi in okolji: preveri izvor, ponovno uporabi, minimalno spremeni, preveri vplive in vrni na kanonično mesto."
---

# POLICA — univerzalna delovna disciplina

**Pravilo:** Kar vzames s police, uporabi ali prilagodi in vrni na pravo mesto. Ne postavljaj nove police, ce obstojeca izpolni potrebo.

## Kdo in kdaj

Izvajaj ne glede na ime, naziv, vlogo, projekt, repozitorij ali vrsto seje. Velja za nacrtovalca, programerja, pregledovalca, sistemskega skrbnika, oblikovalca, pravnega analitika in splosno sejo Codex. Vklopi ob prejemu naloge, pred ustvarjanjem novih sredstev, ob spremembi obsega in pred predajo ali koncem seje. Za povsem bralne ali kratke naloge uporabi skrajsano obliko; ne ustvarjaj birokracije samo zaradi evidence.

Ta skill je **delovni postopek**, ne avtoriteta: obstojece pooblastilo, odlocitve lastnika, projektna pravila in varnostne zahteve imajo prednost. Skill ne odobri kodiranja, brisanja, privilegiranih ukazov, objav ali deljenja podatkov.

## Zacetni pregled (pred spremembo)

1. **Razumi nalogo.** Ugotovi zahtevani rezultat, merilo dokoncanosti, dovoljene posege, pristojnost in razpolozljive vire. Ce pristojnost manjka, ustavi sporni poseg; oznaci blokado.
2. **Poisci polico.** Z najmanjsim potrebnim bralnim pregledom odkrij obstojece datoteke, procese, funkcije, dokumente, komponente, skripte, teste, predloge, konfiguracije, skupne storitve in okolja. Isci po zmoznosti in namenu, ne samo po imenu. Preveri, kdo je lastnik in ali je sredstvo trenutno v rabi. Ce dostopa ni, povej NEPREVERJENO.
3. **Primerjaj moznosti.** Privzeti vrstni red je: ponovno uporabi -> prilagodi na izvornem kanonicnem mestu -> ustvari novo samo ob dokazani vrzeli. Pred ustvarjanjem drugega workspace-a, runnerja, kopije baze, rootfs, GUI pomocnika ali predloge pojasni, zakaj obstojecega ni mogoce varno uporabiti.
4. **Nacrtuj konec ze na zacetku.** Za vsak predviden nov artefakt doloci lokacijo, namen, odgovornega, predvideno zivljenjsko dobo in prehod v trajno hrambo, arhiv ali odstranitveni predlog. Pred vecjimi testnimi okolji preveri razpolozljive vire.

## Pred izvedbo preveri smisel in nacrt

Pri vecjih spremembah najprej bralno ugotovi dejansko stanje in uporabnikov koncni namen, nato pripravi minimalni nacrt ter ga ponovno kriticno preveri proti arhitekturi, odvisnostim, tveganjem in prepovedim. Testiranje ni nadomestilo za presojo nacrta. Ce se tehnicne podnaloge mnozijo, cilj pa se ne priblizuje, preveri smer pred naslednjo gradnjo. Za majhne posege ta kontrola ostane kratka.

## Posebno pravilo: ciscenje veljavnih dokumentov in kanona

- **Preberi celotno poslovno sliko.** Pred interpretacijo posamezne povedi preglej celoten obravnavani dokument, njegove relevantne odvisnosti, veljavne odlocitve lastnika, izjeme in povezane poslovne tokove. Kratek izsek ne sme samostojno postati nova arhitekturna zahteva.
- **Popravi obstojeco polico, ne dodajaj razlage ob njej.** Veljavne dokumente (kanon, kazalo, poslovna pravila, arhitektura, sprejemni testi in podobno) vzemi v pregled, uskladi in vrni na isto kanonicno pot. Ne ustvarjaj vzporednega kanona, dodatnih povzetkov ali indeksov namesto popravljanja izvora.
- **Izvedi dejanski declutter.** V aktivnem dokumentu odstrani zastarele, podvojene, konfliktne ali nepotrebno razdrobljene trditve; veljavne pravilno posodobi in zdruzi. Ohrani obvezne pogoje, izjeme, sledljivost in celovitost poslovnih tokov. Krajse besedilo samo po sebi ni dokaz boljsega dokumenta.
- **Locuj aktivni kanon od zgodovinskega dokaza.** V aktivnih pravilih ni treba obdrzati starega besedila zaradi zgodovine Gita. Zgodovinskih porocil, dokazil in rezultatov testov pa ne popravljaj za nazaj, kot bi bili izvedeni po novih pravilih; oznaci njihovo omejeno casovno/izvedbeno veljavnost, kadar je to potrebno.
- **Preveri celoto po ciscenju.** Ponovno preberi popravljeni dokument in relevantne povezane dokumente; preveri, da ni izgubljena resnicna zahteva, uvedeno novo protislovje, spremenjen mandat ali odtujena zadnja izrecna odlocitev lastnika. Presoja naj temelji na pomenu celotnega postopka, ne na posamezni kljucni besedi.
- **Vrni na isto mesto.** Ohrani prvotno kanonicno pot in namen datoteke. Git zgodovina je mesto sledljivosti prejsnjega besedila; novo dokumentacijo ustvari le za dejansko novo potrebo. Pri nepooblasceni objavi pripravi spremembe za pregled in ne trdi, da je polica urejena.

## Med izvajanjem

5. **Delaj na pravi polici.** Ohrani en avtoritativen vir resnice; ne razmnozuj implementacij ali koncnih verzij brez potrebe. Spremembe opravi na predvidenem mestu, upostevaj Git/okoljske meje, varuj neoddano delo in medsebojne odvisnosti. Utemeljene izjeme dokumentiraj na kratko.
6. **Preveri ustrezno tveganju in nacrtu.** Pred izvedbo izberi najmanjsi zadosten testni nabor in varno okolje v skladu s TESTS.md; za zakljuceno povezano spremembo privzeto izvedi en nacrtovan zakljucni cikel. Ob neuspehu najprej analiziraj izid, odpravi potrjeni vzrok in sele nato smiselno ponovi. Ne poganjaj celotne regresije po vsakem malem popravku. Dodatni varnostni, migracijski in sprejemni testi ostajajo obvezni, kadar tveganje to zahteva; omejitev ciklov ni izgovor za pomanjkljive dokaze. Testno kodo locuj od velikega zacasnega testnega stanja.
7. **Opazuj rast.** Ce se podatki, diski, procesi ali kopije nenavadno mnozijo, najprej diagnosticiraj, omeji dodatno ustvarjanje v svojih pooblastilih in opozori lastnika. Nobena stvar ni odpadek samo zato, ker je stara, velika ali se imenuje tmp.

## Pred zakljuckom seje oziroma predajo

8. **Vrni na polico.** Trajne spremembe in uporabne izsledke shrani na odobreno kanonicno mesto ter predaj identifikatorje/referenco. Zacasne artefakte klasificiraj: aktivno, potrebna edina kopija, obnovljivo, odobreno za odstranitev, neznano. Odstranjuj samo z ustreznim dovoljenjem in preverjeno varnostjo, nikoli na slepo.
9. **Preveri za sabo.** Porocaj, kaj je bilo ponovno uporabljeno, kaj spremenjeno, zakaj je nastalo kaj novega, kateri testi so bili izvedeni/neizvedeni, kaj ostaja na disku in zakaj, ter kje se delo nadaljuje. Ne trdi, da je bilo pospravljeno, ce ni.
10. **Predaj naslednjemu brez ugibanja.** Navedi stanje in omejitve, da druga seja ne obnavlja iste infrastrukture ali ne zamenja starega commita za lokalni WIP. Ne odpiraj novega dela samo zaradi uporabe skilla.

## Prilagoditev obsegu

- **Kratka naloga:** tri vrstice: `Obstojece -> dejanje -> kaj ostane`.
- **Obicajna naloga:** kratek zapis odkritih sredstev, odlocitev ponovno uporabi/prilagodi/novo, minimalni testi, zakljucek.
- **Veliko ali tvegano delo:** uporabi [predlogo](references/predaja.md); navedi dokaze, identiteto verzij, lastnistvo, porabo, okolja, obnovljivost in soglasja.

## Odlocitev

- **READY:** znane police, pot dela, primeren nabor preverjanj in nacrt zakljucka; to NI dovoljenje za izvedbo.
- **REWORK:** obstaja neutemeljeno podvajanje, manjkajo lastnistvo/lokacija ali nacrt pospravljanja.
- **BLOCKED:** manjka pravica, kljucni dokaz, varno stanje ali zunanji pogoj.

Ne zakljuci dela kot urejenega, kadar obstaja nepojasnjen pomemben artefakt, izgubljiva edina kopija ali lokalna sprememba brez predaje. Izogibaj se nepotrebnim obrazcem, novim skriptam in dokumentom samo za dokaz, da je bil skill uporabljen.
