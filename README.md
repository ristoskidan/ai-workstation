UPORABLJAJ Z PREVIDNOSTJO!!! 
Vedno uporabi izolirano okolje z kopijo projekta na katerega delaš. 
Ta agent v kombinacijo z necenzuriranim modelom in slabim nadzorom lahko povzroči NEPOPRAVLJIVO ŠKODO! 
Trenutno dela tako da avtomatski pri zagonu preveri kaj llama-server ima naloženo. 
Skripta za zagon je workstation.sh 

Ai | Workstation 

Agent brez omejitve. Uporablja določen način izvajanja klicov, tako da so napake redke oz. kratkotrajne (po navadi 2 - 3 klice). 
ExecStart=/usr/local/bin/llama-server -m ~/Ornith-u.gguf --alias Ornith-U -fa on -b 2048 -np 1 --min-p 0 -c 190000 -ctk q8_0 -ctv q8_0 --host 127.0.0.1 --port 8080    
^^ Ornith 9b uncensored. Na RTX 3060 je moj to go model kjer je poskočen :) 
ExecStart=/usr/local/bin/llama-server -m ~/gemma4-26B-A4B-it-MXFP4_MOE.gguf --alias Gemma --jinja -fa on -b 2048 -np 1 -c 90000 -ctk q4_0 -ctv q4_0 --min-p 0 --spec-draft-model ~/mtp-gemma4-26B-A4B-it.gguf --spec-type draft-mtp --spec-draft-n-max 3 --host 127.0.0.1 --port 8080 
^^ Gemma je malo počasnejša, a je moj to go model za grda dela. 

