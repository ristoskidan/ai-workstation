---
name: delovna-miza
description: "Soočanje dveh ali več izvornih kandidatov ali dokumentov: vsak posebej odgovori iz svojega vira, nato usklajevanje in vrnitev vsakega kandidata na njegovo POLICO."
---

# DELOVNA MIZA — soočenje kandidatov in vrnitev na POLICO

## Temeljno pravilo

**Na mizo pridejo kandidati s svojih obstoječih mest. Na mizi se soočijo. Vsak kandidat se po preverjeni uskladitvi vrne na svoje izvorno mesto po POLICI.**

Miza je **delovni postopek**, ne novo skladišče, nov kanon, register, arhiv ali nova stalna dokumentacija. Ne ustvarjaj kopij dokumentov samo zato, da so na mizi. Miza je lahko tekoči pogovor ali začasen delovni pregled. Izvirnik vedno ostane avtoritativen na svoji POLICI.

## Kdaj uporabiti

- Ko uporabnik zahteva postavitev več kandidatov »na isto mizo«, soočenje ali uskladitev.
- Ko ena sprememba (npr. fizično preverjena periferija) vpliva na več različnih dokumentov, modulov ali poslovnih tokov.
- Ko izvirni dokumenti navajajo različne razlage, lastništva ali tehnične pogodbe.
- Ko je treba pred spremembami ugotoviti učinke na celoto in nato vrniti minimalne popravke vsakemu izvirniku.

Če gre le za en izoliran dokument brez odvisnosti, zadostuje POLICA; ne vzpostavljaj formalne mize brez potrebe.

## Vloga do drugih pravil

- **POLICA (`delovna-polica`)** določa odkritje, skrbništvo, minimalni poseg, preverjanje in vračanje na isto mesto. Uporabi jo za vsak kandidatov izvor in vsako spremembo.
- Veljavni kanon, zadnja izrecna lastnikova odločitev, pravice dostopa in projektni protokol imajo prednost pred sklepi mize.
- Miza sama nima pravice spremeniti poslovnega pravila, obsega, lastništva ali produkcijske varovalke.
- Razprava, pripravljena sprememba, commit, objava, vedenjski dokaz in formalni sprejem so različna stanja.

## Postopek

### 1. Določi predmet in meje mize

V eni povedi opredeli skupno vprašanje, pričakovan rezultat in kaj **ni** predmet soočenja. Poišči obstoječe vire resnice in potrebna dovoljenja. Če sodelujejo zunanji sistemi, preberi njihovo aktualno stanje; ne sklepaj zgolj iz starih povzetkov. Pri Gitu preveri vejo, HEAD in lokalni/oddaljeni razkorak, kadar je to pomembno.

### 2. Povabi samo potrebne kandidate

Za vsakega navedi:
- **identiteto in izvorno POLICO**: natančna pot, ref, sistem, veja/SHA/verzija;
- **vlogo oziroma predmet presoje**: kaj kandidat dejansko določa ali izvaja;
- **dokazno stopnjo**: odločitev, neposreden dokaz, poročano, predlog, nepreverjeno;
- **pristojnost spremembe** in odvisne porabnike.

Kandidati so lahko dokumenti, izvorna koda, testni primeri, podatkovne pogodbe, fizični dokazi in izvajalski predlogi. **Ne enači njihovih avtoritet.** Dokaz fizične zmogljivosti ni samodejno poslovno pravilo; predlog ni že sprejeta odločitev.

### 3. Najprej zasliši vsakega kandidata posebej — obvezna vrata pred soočenjem

**Ne govori v imenu kandidata, dokler nisi pregledal njegovega relevantnega izvirnega besedila.** Prijazna, verjetna sinteza ni kandidatov odgovor. Za vsak kandidatov odgovor:

1. **Zadrži točno uporabnikovo vprašanje in obseg.** Posebej prepoznaj, ali se sprašuje o *podprtih fizičnih napravah*, programskih integracijah, topologiji, poslovnih postopkih ali nečem drugem. Ne zamenjuj teh pojmov, četudi so povezani. Če uporabnik zoži vprašanje, prejšnje širše razprave takoj podredi novi meji.
2. **Preberi izvirnik**, ne le predhodnega povzetka ali rezultata iskanja. Preišči tudi pomenske sopomenke, izjeme, relevantne razdelke in izrecno navedene odvisnosti. V dolgem dokumentu preberi povezani kontekst, ne iztrgane vrstice. Navedi izvorno pot in razdelek/vrstice ali drug preverljiv kazalec.
3. **Naj kandidat odgovori iz svoje pristojnosti.** Jasno loči (a) izrecno vprašanje ali odprto zahtevo, (b) že določeno pravilo, (c) delno izvedbo oziroma manjkajoč dokaz, (d) temo, o kateri dokument molči. Molk ni samodejno odprto vprašanje, napaka ali predlog nove funkcije.
4. **Ob vsakem sklepu označi izvor:** IZRECNO V VIRU / POROČAN DOKAZ / IZPELJAVA / ODPRTO LASTNIŠKO VPRAŠANJE / NI PODATKA. Če vir nekaj omenja kot prihodnji pogoj, ne trdi, da gre za splošno neodločeno arhitekturo. Če dokaz podpre zmožnost strojne opreme, ne označi programske integracije za izvedeno.
5. **Predstavi odgovor vsakega kandidata ločeno.** Dovoli tudi odgovor »Ne, v tem dokumentu ni odprtega vprašanja o tej temi«. Ne polni praznine s hipotetičnimi vprašanji.

**Stop pravilo:** dokler niso vsi relevantni kandidati samostojno odgovorili na točno vprašanje (ali so označeni NEPREVERJENO z razlogom), ne preidi na primerjavo, predloge, odločitve, naslednjo nalogo ali spremembe. Če uporabnik zahteva samo ugotovitev, se po teh odgovorih ustavi.

### 4. Sooči dejanske odgovore, ne združuj jih na silo

Za vsako točko soočenja preveri:
1. Kje kandidati trdijo isto, kaj je preverjeno in kaj še manjka?
2. Kje si nasprotujejo ali se prekrivajo, in katero veljavno pravilo rešuje konflikt?
3. Katere vhodne/izhodne pogodbe in resnične posledice za druge kandidate nastanejo?
4. Kaj je treba prilagoditi **pri vsakem izvirniku posebej** in kateri preizkus pokaže pravilnost?
5. Kaj zahteva novo lastnikovo odločitev in kaj je zgolj izvedbeno vprašanje?

Ne zamenjaj »združevanja razlage« z združevanjem zalogovnih identitet, modulov, odgovornosti ali datotek. Konflikt, ki ga ni mogoče dokazno razrešiti, označi **ODPRTO**, ne izmisli si pravila.

### 5. Razsodba mize

Za vsakega kandidata posebej določi eno od stanj:
- **BREZ SPREMEMBE**: obstoječa POLICA že ustreza skupnemu zaključku;
- **POPRAVI NA IZVORU**: jasna minimalna sprememba in pripadajoči testi;
- **POČAKA NA ODLOČITEV**: natančno opredeljeno lastniško vprašanje, ostali neodvisni kandidati lahko napredujejo;
- **BLOKIRANO**: manjkajo pooblastila, dokazi, integriteta ali varna odvisnost.

Pokaži razloge in čezmejne učinke. Ne razglašaj vseh kandidatov za sprejete zaradi uspeha enega.

### 6. Vrnitev vsakega kandidata na njegovo POLICO

Za vsako odobreno spremembo:
1. ponovno odpri **isti izvor**, preveri aktualno verzijo in stanje WIP;
2. uporabi najmanjši skladen popravek **na originalni kanonični poti**;
3. ohrani vse druge veljavne zahteve in izvorno sledljivost;
4. izvedi ustrezne lokalne, integracijske in negativne teste;
5. preveri dejanske porabnike, odvisnosti in učinke na druge kandidate;
6. vrni spremembo v odobren repozitorij/sistem po veljavnem postopku objave in dovoljenjih;
7. ponovno preveri, da sta se izvor in odvisni kandidati uskladila.

Ne ustvarjaj dodatnega »usklajenega glavnega dokumenta« namesto sprememb pri izvorih. Če je potreben zgodovinski dokaz, ga shrani le v **že obstoječi evidenci dokazov**, ne v aktivni mizi. Ne prepisuj zgodovinskih dokazov za nazaj.

### 7. Pospravi mizo

Ko je vsak kandidat vrnjen ali izrecno označen kot odprt/blokiran, odstrani rešene točke iz tekoče mize. V zaključku podaj kratko matriko: **kandidat → prvotna pot → rezultat soočenja → dejanski popravek → preveritev → stanje vrnitve**. Uporabniku pokaži samo res odprte odločitve in ovire.

Miza ne hrani kronologije, ne postane register agentov ali nalog in ne podvaja projektnega plana. Trajni rezultati živijo na lastnih POLICAH; sledljivost sprememb v obstoječi Git zgodovini oziroma namenski evidenci.

## Preprečevanje ponovitve preverjenih napak

- **Ne preskakuj obravnave kandidatov.** Prejšnja odpoved: ob vprašanju »kateri dokument ima odprta vprašanja o infrastrukturi, s katero delujemo« je bila podana lastna razlaga o strežniku, omrežju, fiskalni topologiji in arhitekturi. Po uporabnikovi zožitvi na *same podprte naprave* bi moral biti izveden takojšen ponovni, kandidat-po-kandidat bralni pregled.
- **Ne zamenjaj vrste vprašanja.** »Podprta naprava« (npr. model skenerja/tiskalnika ali podprti telefon) ni isto kot »registrirana elektronska naprava za FURS«, »kjer aplikacija teče« ali »podprt poslovni postopek«. Kadar se beseda *naprava* uporablja v različnih pomenih, jih označi, ne prelivaj.
- **Ne izmišljaj kandidatovih vprašanj.** Izrecno odprto vprašanje, vprašanje zaradi manjkajočega dokaza in tvoja zamisel za razširitev morajo biti tri jasno ločene kategorije. Ne pripiši kandidatu tega, kar bi ga ti rad vprašal.
- **Ne prehitevaj v razvoj.** Potrditev 32 fizičnih skenov ne omogoča sklepa, da so Office/Servis/POS že integrirani. Prav tako ne odredi naslednje poslovne naloge, dokler miza obravnava trenutno vprašanje.
- **Upoštevaj uporabnikove popravke kot popravek metode.** Pojasni konkretno prejšnjo zamenjavo obsega, popravi odgovor in ne ponovi enakega razširjanja v naslednjem odgovoru.
- **Ne spreminjaj kandidata zgolj zato, ker je na mizi.** Tudi popoln pregled se lahko konča z BREZ SPREMEMBE. Pri »za zdaj brez sprememb« ostane miza izključno bralna, dokler uporabnik ne spremeni obsega.

## Hitra kontrola pred odgovorom

1. Ali odgovarjam na **zadnje dobesedno vprašanje**, ne na svojo bolj zanimivo različico?
2. Ali je vsak kandidat spregovoril **iz dokumenta s sledljivo oporo**?
3. Ali sem izrecno ločil **navedeno, manjkajoč dokaz, molk in svojo hipotezo**?
4. Ali sem preveril, da ista beseda (npr. naprava, vstop, podpora) v različnih dokumentih nima različnega pomena?
5. Ali sem se po zadostnem odgovoru ustavil, namesto da bi brez naročila predlagal spremembe?

## Varovalke

- Ne spreminjaj izvornih datotek, dokler ni preverjeno lastništvo, pravica posega in zadnja relevantna odločitev.
- Ne prenesi kandidata na drugo POLICO zaradi priročnosti; premik zahteva posebno utemeljitev in odobritev.
- Ne briši lokalnega WIP, ne resetiraj divergirane veje in ne uporabljaj prisilnih objav.
- Ob več kandidatih preveri celoto **pred** popravki in **po** popravkih; lokalno uspešen test ne zadostuje za sprejem medsebojnih tokov.
- Ne izumljaj novih sestankov, sodelavcev, datotek ali infrastrukture za izvedbo mize.
- Če neposrednega dostopa do izvirnika ni, pripravi jasen predajni popravek z navedbo originalne poti; stanje vrnitve označi **NEPREVERJENO**, nikdar »vrnjeno«.

## Zgoščen primer

**Tema:** fizično preverjeni skenerji in tiskalnika vplivajo na vnos artiklov, LOT identiteto, servisne dokumente in POS.

**Kandidati:** poročilo fizičnega testa (dokazna POLICA), veljavna poslovna pravila (kanonska POLICA), Officeov podatkovni model (izvorna koda), servisni tok (izvorna koda), POS/tisk (izvorna koda) in povezani sprejemni testi (testna POLICA).

**Soočenje:** kaj res dokazujejo naprave, katere informacije sme interpretirati vsak tok, katera identiteta in pristojnost ostaneta nespremenjeni, kaj mora biti testirano skupaj.

**Vrnitev:** vsak kandidat prejme samo svoj potreben popravek na svoji prvotni poti; testno poročilo ostane nespremenjen zgodovinski dokaz; nerešene poslovne odločitve ne postanejo implicitna koda.
