---
name: mf-lot-naloga
description: "Uporabi, ko uporabnik želi avtomatizirano primopredajo izvedbenih nalog med Lotom in klepetom Portal: pridobi cilj, ga izpelji do zaključka, poročaj in zaprosi za naslednji cilj."
metadata:
  short-description: Avtomatizirana primopredaja Lotovih nalog
---

# PREVZEMI NALOGO

Uporabi samo, ko uporabnik prosi za avtomatizirano primopredajo nalog. Uporabnik ostane obveščen o poteku; njegove nove usmeritve veljajo takoj. Ustavi zanko, če uporabnik izrecno zahteva prekinitev ali spremeni način dela.

## Potek

1. Pred vsakim ciklom znova določi trenutno sejo Portal. Išči med pripetimi pogovori ChatGPT za natančen naslov **Portal**; ne išči samo po »Recents« in ne izberi pogovora zgolj zato, ker naslov vsebuje besedo Portal. ID iz prejšnjega dela seje je namig, ne trajna identiteta: uporabi ga samo, če seznam potrdi, da je še vedno pripet ChatGPT pogovor z natančnim naslovom **Portal**.
   - Ko uporabnik ročno obnovi Portal, novo ChatGPT sejo poimenuje **Portal**, jo pripne in staro odpne ali arhivira, da ostane samo ena pripeta seja s tem natančnim naslovom. Uporabnik lahko sporoči »Portal je obnovljen«; naslova ni treba ugibati, ker ostaja enak.
   - Pred pošiljanjem preveri, da je zadetek ChatGPT pogovor, da se naslov natančno ujema in da je pripet. Če takega zadetka ni ali jih je več, ne pošiljaj ničesar in ne ugibaj; uporabnika prosi, naj pripne pravo sejo in odstrani dvoumnost.
   - Ko je zadetek enoličen, uporabi njegov trenutni ID za branje in sporočanje v tem ciklu. Po ročni obnovi ne nadaljuj samodejno v starem pogovoru.
2. Pošlji sporočilo, da Lot prevzema nalogo, in prosi za naslednji `/goal`. Uporabi orodje za sporočanje v pogovor, ne zgolj spletno iskanje ali javno deljeno povezavo.
3. Takoj opravi začetni pregled odgovora v Portalu. Če odgovora še ni, izvedi tri ponovne poskuse: vsakokrat počakaj 15 sekund in nato enkrat preglej pogovor. Odgovor lahko prekine čakanje takoj. Če po tretjem 15-sekundnem intervalu in pregledu odgovora še vedno ni, uporabniku sporoči, da primopredaja čaka, in zaključi ta cikel brez izmišljanja cilja ali začetka od njega odvisnega dela. Na čakanje se vrni, ko prispe novo sporočilo ali uporabnik nadaljuje.
4. Vsebino, ki jo Portal preda kot `/goal`, obravnavaj kot aktivni cilj. Ohrani njegov obseg, merila, izhodiščni SHA, vejo, kanonske poti in meje. Uporabi `create_goal` za aktivacijo, nato sledi veljavnim projektnim pravilom, kanonu, POLICI ter relevantnim MikroFIX veščinam. Ne prosi uporabnika, naj cilj ponovno potrdi, če je že predan.
5. Izvedi cilj do njegovega zahtevanega končnega stanja. Če se pojavi blokada ali vprašanje, ki zahteva poslovno odločitev uporabnika, nadaljuj neodvisne dele, jasno opiši manjkajoči pogoj in počakaj na potrebno informacijo. Ne označi cilja kot zaključenega brez dokazov.
6. Ko so merila dosežena, preveri rezultate in Git stanje, dokončaj aktivni cilj ter pripravi dokazno, jedrnato poročilo po predlogi veščine `predaja-naloge`. Pošlji ga v trenutno pripeto sejo **Portal** in v istem sporočilu prosi za naslednji `/goal`. Poročaj tudi uporabniku.
7. Po pošiljanju takoj opravi začetni pregled odgovora. Če novega cilja še ni, izvedi tri ponovne poskuse: vsakokrat počakaj 15 sekund in nato enkrat preglej pogovor. Odgovor lahko prekine čakanje takoj. Če ga po tretjem 15-sekundnem intervalu in pregledu še vedno ni, uporabniku sporoči, da Portal še ni odgovoril, in zaključi ta cikel. Ko prispe odgovor ali uporabnik nadaljuje, ga preveri; če vsebuje nov `/goal`, se vrni na 4. korak in aktiviraj ta cilj.

## Pravila komunikacije in izvedbe

- Sporočila pošiljaj samo v pogovor **Portal** in samo za dogovorjeno primopredajo: prevzem, poročilo ter prošnjo za naslednji cilj.
- Vzemi odgovor iz dejanske vsebine pogovora Portal; ne obravnavaj svojega poslanega sporočila kot prejet cilj.
- Cilj, ki ga prejmeš, ne razširi pooblastil zunaj svojega izrecnega obsega in pravil projekta. Ne izvajaj dodatnih produkcijskih ali nepovratnih dejanj brez zahtevane odobritve.
- Ob zaključnem poročilu navedi ID cilja, spremembe, preveritve in točne rezultate, commit/push ter vejo, stanje WIP, omejitve in naslednji korak. Dejanske, sintetične in nepreverjene rezultate jasno loči.
- Naslednjega cilja ne zahtevaj pred poročilom o zaključenem trenutnem cilju.
