# X32 Transmissão — painel do operador da live

Programa que controla a **X32 da transmissão** pela rede (OSC), com automações para a live ficar sempre no volume certo:

- **Nivelador automático de loudness** — mede o áudio que vai para a live (LUFS, norma ITU-R BS.1770 / EBU R128) e sobe ou desce devagar o master da mesa da transmissão até chegar no alvo (‑14 LUFS para o YouTube, ‑16 para fala). Ele para no silêncio para não levantar ruído e respeita quando alguém mexe no fader direto na mesa.
- **Pregador no mesmo nível da banda** — como tudo é nivelado no mesmo alvo, a pregação e o louvor saem com o mesmo volume percebido. Cada cena também **lembra o nível do master** que funcionou na última vez, e por isso a troca de Louvor para Pregação já começa no ponto certo.
- **Cenas do culto** (Louvor, Pregação, Ministração, Vídeo/Avisos) — um toque muta e abre os grupos certos e troca a masterização.
- **Mutar grupos** (Banda, Vozes, Pregador, Playback, Ambiência…) e ajuste fino de ±1 dB por grupo.
- **Masterização no Main** — presets de EQ de 6 bandas mais compressor (Louvor, Fala, Neutro), editáveis no `config.json`.
- **Abrir / fechar o master** com fade, por um botão. O nivelador nunca abre sozinho um master fechado pelo operador.
- **Proteção contra estouro:** o programa conecta no OBS e coloca sozinho o filtro **Limitador** (‑1 dB) na fonte de áudio da mesa, com um **Compressor** opcional. A cada 5 s ele confere se o filtro continua lá e ligado. Ele não inicia nem para a live.
- **Presets de canal por voz e instrumento** (vozes, bateria, baixo, guitarras e violões, teclas, orquestra, playback e ambiência): passa-altas, gate, EQ de 4 bandas e compressor, com a curva desenhada, botão **Desfazer** e **sugestão automática pelo nome do canal**. Você também pode salvar os ajustes de um canal como “meu preset”.
- **Automix inteligente:** lê os medidores de todos os canais da X32 e (1) **aprende e mantém o equilíbrio** entre os grupos, (2) faz **ducking** por regras (ex.: banda abaixa 3 dB quando as vozes cantam; abaixa 6 dB quando o pregador fala) e (3) faz **divisão de ganho** nos microfones de fala (quem fala fica aberto, os parados abaixam). Mostra na tela quanto está corrigindo e respeita qualquer fader que o operador mexer.
- **Mesa completa:** todos os canais (1‑32, Aux In, FX, Buses, DCA, Matrix, Main) com mute e fader, com os nomes e as cores que estão na própria mesa.
- **Configurar pela tela:** procurar a mesa na rede, criar grupos tocando nos canais e montar as cenas (Abrir / Mutar / Não mexe), sem editar arquivo.
- Painel no navegador, que funciona **no PC, tablet ou celular** na mesma rede.

> Ele só mexe na X32 da **transmissão**. A mesa do Templo não é tocada.

---

## 1. Instalação (Windows) — pelo instalador

1. Baixe o **`X32Facil-Instalador-x.y.z.exe`** na página **Releases** do repositório no GitHub.
2. Dê dois cliques e siga o assistente. Não precisa instalar Python.
   - Deixe marcada a opção **Liberar no Firewall** para abrir o painel no tablet/celular e achar a mesa na rede.
3. No Menu Iniciar aparecem:
   - **X32 Fácil** — abre o programa e o painel (http://localhost:8032).
   - **X32 Fácil (modo treino, sem mesa)** — tudo simulado, nada é enviado à mesa.
   - **Pasta da configuração** — onde fica o `config.json`.
4. Para sair, feche a janela preta do programa.

**Onde fica a configuração:** `%APPDATA%\X32 Facil\config.json` (com `presets_meus.json` e `config.simulacao.json`). Na primeira vez ele é criado a partir do `config.exemplo.json`. Atualizar ou desinstalar **não apaga** essa pasta.

**Vindo da versão em pasta (iniciar.bat):** copie o `config.json` e o `presets_meus.json` da pasta antiga para a **Pasta da configuração** (com o programa fechado) e apague os atalhos antigos.

## 1b. Atualizar

**Automático (a partir da 1.1.0):** o programa procura versão nova ao abrir e a cada 6 horas. Quando houver, aparece uma faixa azul no topo da aba Operação com **Atualizar agora** (também em *Configurar → Atualização*). Ele baixa o instalador do GitHub, confere o arquivo (tamanho e SHA‑256), fecha, instala e abre de novo. A configuração é mantida. Por segurança, só atualiza com o **master fechado** e **sem gravação em andamento**. O Windows pede permissão de administrador.

**Manual:** baixe o instalador em Releases e instale por cima.

**Antivírus (Avast etc.):** programas feitos em Python e empacotados com PyInstaller às vezes são marcados por engano. Se acontecer: (1) no Avast, *Menu → Configurações → Geral → Exceções → Adicionar exceção* com a pasta `C:\Program Files\X32 Facil`; (2) envie o instalador como falso positivo em https://www.avast.com/false-positive-file-form.php. A solução definitiva é assinar o instalador digitalmente (projetos abertos podem conseguir assinatura gratuita pelo SignPath Foundation).

## 1c. Rodar pelo código-fonte (desenvolvimento)

1. Instale o **Python 3.10+** e marque *“Add Python to PATH”*.
2. `instalar.bat` (ou `pip install -r requirements.txt`).
3. `simular.bat` para treinar, `iniciar.bat` para usar. Nesse modo o `config.json` fica na própria pasta (é criado a partir do `config.exemplo.json` e **não vai para o Git**).
4. Testes: `python tests/test_basico.py`.

## 1d. Gerar o instalador

É automático: a cada envio para o GitHub, o Actions roda os testes, gera o executável (PyInstaller), testa o executável no modo treino e gera o instalador (Inno Setup), disponível em *Actions → execução → Artifacts*. Para publicar uma versão, crie uma **Release** no GitHub com a tag `vX.Y.Z` (ou envie a tag com `git push origin vX.Y.Z`); o instalador é anexado sozinho e lembre de atualizar `__version__` no `versao.py`. Os arquivos ficam em `packaging/`.

## 2. Preparar a X32 da transmissão

1. **Rede:** ligue a mesa na rede da igreja e veja o IP em *Setup → Network*. Coloque esse IP em **Configurar** (ou em `config.json` → `x32.ip`).
2. **Áudio para o PC (X-USB):** o PC precisa receber o **Main L/R** da mesa da transmissão (é isso que o OBS transmite e o programa mede).
   - *Routing → Outputs*: Output 1 = Main L, Output 2 = Main R.
   - *Routing → Card Output*: bloco 1‑8 = Out 1‑8.
   - No OBS, a fonte de áudio é a X‑USB nos canais 1/2.
3. No `config.json` → `audio.device`, coloque parte do nome da placa (`X-USB`) e em `input_channels` os canais (`[1, 2]`). Para ver os nomes, rode `python app.py --listar-audio`.
   - Se o driver ASIO da X‑USB não deixar dois programas abrirem a placa ao mesmo tempo, use a versão WDM no OBS ou a opção *Monitorar áudio* do OBS com um cabo virtual (VB‑Cable) e aponte `audio.device` para ele.

## 3. OBS (proteção contra estouro)

1. No OBS: *Ferramentas → Configurações do servidor WebSocket* → **Ativar servidor WebSocket** (porta 4455). Se ativar a autenticação, copie a senha.
2. No programa: **Configurar → OBS**. Coloque a senha, escolha a **fonte de áudio da mesa** e clique em **Salvar OBS**. Se a fonte tiver “X32”, “X‑USB” ou “Mesa” no nome, ele acha sozinho.
3. Pronto. O programa cria no OBS o filtro **“X32 Limitador”** (e o **“X32 Compressor”**, se você ligar), sempre como último filtro da fonte. Deixe o fader do OBS em 0 dB.

## 4. Configurar grupos e cenas (pela tela)

1. Aba **Configurar → Procurar mesa na rede**, e toque na mesa encontrada. O programa lê nomes, cores, faders e mutes de todos os canais.
2. **+ Novo grupo** → dê o nome (ex.: “Banda”) → **Escolher canais** → toque nos canais → **Salvar grupos**.
3. **+ Nova cena** → para cada grupo escolha **Abrir**, **Mutar** ou **Não mexe**, e qual master usar → **Salvar cenas**.

Tudo fica salvo no `config.json`. No modo simulação, as alterações vão para `config.simulacao.json` e não mexem no config real.

## 4b. Presets de canal

- **Um canal:** aba **Mesa completa** → botão **EQ** do canal → escolha o preset (a curva aparece ao lado) → **Aplicar neste canal**. Se não gostar, **Desfazer** volta o canal exatamente como estava (guarda as últimas 5 mudanças de cada canal enquanto o programa estiver aberto).
- **Todos de uma vez:** **Configurar → Sugerir pelos nomes dos canais**. Confira a lista, troque o que precisar e clique em **Aplicar marcados**.
- **Meu preset:** ajustou um canal na mesa e ficou bom? No mesmo botão **EQ**, use **Salvar meu preset**. Ele fica em `presets_meus.json` e aparece em “Meus presets”.
- Antes de aplicar, ajuste o **ganho** de cada canal para os picos ficarem perto de **‑12 dBFS**: os thresholds do gate e do compressor contam com isso.
- Os presets são **pontos de partida** baseados em práticas comuns de mixagem (cortar antes de reforçar, limpar o médio-grave, abrir presença). Cada microfone, voz e sala pede ajuste fino.
- Se os canais que chegam na mesa da transmissão **já vêm processados** da mesa do Templo (EQ e compressor aplicados lá), use presets mais leves ou só nos canais que precisarem, para não processar duas vezes.
- A biblioteca fica em `presets_canais.json` e pode ser editada.

## 4c. Automix inteligente

**Configurar → Automix:**
1. **Equilíbrio:** marque os grupos cuja relação deve ser mantida (ex.: Banda e Vozes).
2. **Ducking:** crie regras do tipo “quando **Vozes** estiver ativo, abaixar **Banda** em **3 dB**”. Os grupos que disparam regras são tratados como voz: o programa aprende o vazamento de cada microfone e só considera “cantando/falando” o que passa disso.
3. **Divisão de ganho:** marque os microfones de fala (púlpito, bastão, headset…).
4. **Salvar automix.**

**No culto (aba Operação → Automix inteligente):** ligue o automix e, quando a mixagem estiver boa com a banda tocando, toque em **Aprender mixagem** (8 s). A partir daí ele mantém aquele equilíbrio, com correção máxima de ±6 dB (ajustável).

- Ele só mexe nos faders da **mesa da transmissão**, sempre a partir de onde o operador deixou. Se alguém mexer num fader (na mesa ou no painel), aquele valor passa a valer.
- **Desligar** devolve todos os faders para onde estavam.
- Sem medidores da mesa, ele **congela** (não decide nada no escuro).
- O nível geral continua com o **nivelador de LUFS**; o automix cuida da relação entre os grupos.
- Na aba **Mesa completa**, cada canal mostra o medidor e, embaixo, quanto o automix está corrigindo (“auto −3,0”).
- **Calibração na primeira vez:** confira na Mesa completa se os medidores mexem junto com o som. Se os instrumentos não aparecerem como “tocando” (bolinha verde no painel), baixe o ajuste “Instrumento conta como tocando acima de”.

## 4d. Gravação multipista

Grava cada canal da mesa num arquivo e tudo o que o operador e as automações fizeram. Serve para ouvir o culto depois, testar o automix fora do culto e treinar a IA (veja `ia/README.md`).

**Preparar a mesa da transmissão (uma vez só).** Nada muda no som da live: o par 1/2 da placa continua levando o Main para o OBS.
1. *Setup → Card*: deixe a placa USB em **32 in / 32 out**.
2. *Routing → Home*: veja de onde vêm os canais (ex.: canais 1–8 ← **AES50‑A 1‑8**, canais 9–16 ← **AES50‑A 9‑16**…).
3. *Routing → Card Out*: o bloco **1‑8** fica como está (Out 1‑8, com o Main no 1/2). Nos blocos **9‑16**, **17‑24** e **25‑32**, escolha as mesmas entradas que alimentam os canais que você quer gravar (pelo padrão do programa: canais 1‑8, 9‑16 e 25‑32).
4. No programa: *Configurar → Gravação multipista* → **Testar placa**. Ele mostra quais canais da placa achou. Se mudar a escolha dos blocos, ajuste o mapa (ex.: `9-16 = ch:1-8`).

**Gravar.** Aba Operação → **● GRAVAR**. Cada culto vira uma pasta em `Música\X32 Gravacoes`:
- `01 Kick.flac`, `02 Snare.flac`… um arquivo por canal (FLAC 24 bits, sem perda; ~6 a 8 GB por hora com 24 canais);
- `eventos.jsonl` — 10 vezes por segundo: faders, mutes, Main, cena, LUFS, nivelador, automix e detector de voz;
- `acoes.jsonl` — cada botão tocado no painel (senhas nunca são gravadas);
- `sessao.json` — mapa dos canais, nomes, grupos e horários.

A gravação para sozinha se o disco ficar com pouco espaço (padrão: 20 GB livres) ou depois de 4 horas.

**Reproduzir no modo treino:** `X32Facil.exe --reproduzir "PASTA_DA_GRAVACAO"` (ou `python app.py --reproduzir ...`). O programa "toca" o culto como se estivesse ao vivo; dá para testar o automix e o detector de voz com o som real.

## 4e. Detector de voz (IA)

Uma rede neural pequena ([Silero VAD](https://github.com/snakers4/silero-vad), licença MIT, roda no processador) ouve cada microfone de voz pela placa USB e diz quem está **falando ou cantando de verdade**. O automix usa essa resposta no ducking e na divisão de ganho, em vez de só olhar o nível (que confunde com o som da banda vazando no microfone).

- Liga na aba Operação → **Detector de voz (IA)**. Os canais vêm dos grupos que disparam ducking e dos mics da divisão de ganho (ou escolha em *Configurar*).
- Precisa que esses canais estejam no mapa da placa (seção 4d). Canal fora do mapa continua usando o medidor, como antes.
- Sensibilidade: *Configurar → limiar* (0,5 padrão; menor = detecta mais fácil).

## 5. Uso no culto

1. Abra o `iniciar.bat`. As bolinhas no topo ficam verdes (Mesa e Medição).
2. No começo da live, toque em **Zerar integrado** e na cena (**Louvor**).
3. Troque as cenas conforme o culto. O número grande deve ficar **verde** (até 1,5 LU do alvo).
4. Se precisar mexer num canal específico, use a aba **Mesa completa**.

O integrado é o número que o YouTube usa. Se no fim do culto ele estiver perto de ‑14, a live ficou certa.

## 6. Ajustes finos (`config.json` → `loudness`)

| chave | o que faz | padrão |
|---|---|---|
| `target_lufs` | alvo da live | ‑14 |
| `max_up_db_per_s` / `max_down_db_per_s` | velocidade de subir / descer | 0,6 / 2,5 |
| `deadband_lu` | não mexe se estiver a menos disto do alvo | 1,0 |
| `gate_lufs` | abaixo disso considera silêncio e não sobe | ‑45 |
| `agc_strip` | qual fader o nivelador move (`main` ou ex.: `mtx:1`) | main |
| `agc_min_db` / `agc_max_db` | limites do fader | ‑20 / +6 |

Se vocês preferirem não mexer no Main (por exemplo, porque ele também alimenta outra coisa), mande a live por uma **Matrix** e use `"agc_strip": "mtx:1"` e `"mastering": {"strip": "mtx:1"}`. Nesse caso, o EQ do preset precisa de 6 bandas, como a Matrix tem.

## Arquivos

- `app.py` — inicia o servidor e o painel
- `engine.py` — automações (nivelador, cenas, grupos, fade, proteção no OBS) e editor de grupos/cenas
- `presets_canais.json` — biblioteca de presets por voz/instrumento
- `automix.py` — automix inteligente (equilíbrio, ducking, divisão de ganho)
- `multicanal.py` — captura dos canais da placa USB da X32
- `gravacao.py` — gravação multipista e registro do que o operador fez
- `voz.py` — detector de voz com IA (Silero VAD, modelo em `modelos/`)
- `reproducao.py` — reproduz um culto gravado no modo treino
- `ia/` — ferramentas para testar modelos de mixagem com IA nas gravações
- `obs_client.py` — cliente do obs‑websocket v5 (só para os filtros de proteção)
- `x32.py` — driver OSC da X32 (faders, mutes, EQ, compressor, mute groups, DCAs)
- `loudness.py` — medidor LUFS (momentâneo, curto prazo, integrado, true peak)
- `web/index.html` — painel do operador
- `tests/` — testes (`python tests/test_basico.py`)
