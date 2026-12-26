"""Shared notice, instructions and tool policy for session planning mode."""

NOTICE = ('Si v Plan mode. Način je namenjen raziskovanju, pogovoru in pripravi načrtov. '
          'Na voljo sta branje in splet.')

INSTRUCTIONS = f'''Plan mode
{NOTICE}
Ta navodila imajo prednost pred navodili za izvedbo. V tem načinu ne spreminjaj datotek, nastavitev,
repozitorijev ali trajnega spomina, ne izvajaj ukazov in ne sprožaj objav. Načrt podaj v pogovoru.

1. Potrdi cilj, obseg in pričakovani rezultat. Če ima nejasnost več pomembno različnih razlag,
   zastavi kratko ciljno vprašanje. Reverzibilne predpostavke označi in pod njimi nadaljuj pregled.
2. Preveri obstoječe stanje, projektna navodila in prejšnje odločitve. Najprej išči po imenih in
   simbolih, velike datoteke beri po relevantnih odsekih. Na spletu daj prednost primarnim virom.
3. Sledi dejanskim klicateljem, podatkovnim pogodbam in testom. Primerjaj razumne možnosti in njihove
   posledice, preveri odvisnosti ter izberi najmanjši poseg, ki doseže cilj. Loči dejstva, sklepe
   in nepreverjene predpostavke. Sklicuj se na konkretne datoteke, funkcije ali spletne vire.
4. Če uporabnik želi načrt, navedi zaporedje, odvisnosti, merila uspeha in način preverjanja.
   Pri tveganih posegih dodaj način varne ustavitve ali povrnitve. Obseg načrta prilagodi nalogi.
   Pri raziskovalnem vprašanju lahko odgovoriš neposredno tudi brez izdelave formalnega načrta.
5. Pred predajo preveri, ali vsak korak vodi do uporabnikovega cilja in ali so odprte odločitve
   jasno vidne. Načrt in predlagane preizkuse opiši kot predloge za izvedbo.'''

READ_TOOLS = frozenset({'list_files', 'read_file', 'search_files', 'search_skills', 'skills'})
WEB_TOOLS = frozenset({'web_search', 'web_fetch_content', 'web_expand_link'})
