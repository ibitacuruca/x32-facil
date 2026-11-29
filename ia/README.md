# Testes de mixagem com IA

Ferramentas para testar modelos de mixagem automática com os cultos gravados pela
**Gravação multipista** do X32 Fácil, fora do culto e sem mexer na mesa.

## 1. Reproduzir um culto gravado no programa (automix + detector de voz)

```
python app.py --reproduzir "C:\Users\...\Music\X32 Gravacoes\2026-12-06 1000 culto" --inicio 20:00
```

O programa abre no modo treino e "toca" o culto: medidores, detector de voz, LUFS e
nivelador funcionam com o som real gravado, e os movimentos de fader do operador se
repetem na hora certa. Dá para ligar o automix e o detector de voz e ver o que eles
teriam feito. Nada vai para a mesa.

## 2. Exportar um trecho para os modelos de IA

```
python ia/exportar_stems.py "PASTA_DA_GRAVACAO" --inicio 12:30 --duracao 30 --canais ch:1-8 --saida teste_bateria
```

Cria `teste_bateria/tracks/01_....wav` (um arquivo por canal, numerados) e
`teste_bateria/mix_operador.wav` (a mix que o operador fez naquele trecho).

## 3. Rodar um modelo (automix-toolkit)

O [automix-toolkit](https://github.com/csteinmetz1/automix-toolkit) tem modelos já
treinados para **bateria** (ENST-Drums): o *DMC* (calcula ganho e pan de cada canal,
como faders) e o *Mix-Wave-U-Net* (gera o áudio mixado). Precisa de internet e de
PyTorch, por isso fica fora do instalador. Num computador com Python 3.10+:

```
git clone https://github.com/csteinmetz1/automix-toolkit.git
cd automix-toolkit
pip install -e .
mkdir -p checkpoints
curl -L -o checkpoints/enst-drums-dmc.ckpt https://huggingface.co/csteinmetz1/automix-toolkit/resolve/main/enst-drums-dmc.ckpt
python scripts/inference.py checkpoints/enst-drums-dmc.ckpt ../teste_bateria/tracks
```

Isso gera `mix.wav`. O modelo de bateria espera os canais na ordem em que foi
treinado (bumbo, caixa, tons, overheads…); confira a ordem dos arquivos.

> Estes passos seguem o README do automix-toolkit e ainda não foram rodados com uma
> gravação da igreja.

## 4. Comparar

```
python ia/comparar.py teste_bateria/mix_operador.wav automix-toolkit/mix.wav
```

Mostra LUFS integrado, quanto o volume varia e o true peak de cada mix. O mais
importante é **ouvir** as duas.

## Próximos passos

- Com algumas horas de cultos gravados, treinar um modelo próprio que aprende com o
  `eventos.jsonl` (o que o operador fez) em vez de só com o som.
- Se um modelo for bem, ele entra no programa como **sugestão** para o automix, com
  os mesmos limites de hoje (no máximo ±6 dB, devagar, e o operador sempre manda).
