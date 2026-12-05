# OMEGA Neural Core — demo local

Demo independente; não modifica os HTML, pesos ou checkpoints existentes. Requer Python 3.10+ e não instala dependências nem acessa serviços externos.

## Executar

```sh
cd experiments/iuk-omega-neural-core/demo
python3 server.py
```

Abra `http://127.0.0.1:8765`. O servidor escuta somente no loopback. Para encerrar, use `Ctrl+C`. Os dados persistem em `demo/data/state-v1.json`; snapshots versionados ficam em `demo/data/snapshots/`. Faça cópia externa se precisar de durabilidade além deste ambiente.

## O que é / o que não é

- Notas, tarefas e experimentos são dados locais recuperáveis (esquema v1, revisão crescente), não pesos nem treinamento. Deduplicação é textual após normalização simples; sinal de contradição é heurístico, restrito a textos iguais após remover uma negação explícita.
- Snapshots podem ser criados/restaurados pela interface; antes de restaurar, o estado atual também é guardado. Importação JSON é limitada a 1 MB/500 itens e mesclada com deduplicação. Estado persistente: até 500 registros e 4 MB; snapshots: até 25 arquivos, 4 MB cada e 64 MB agregados. Os limites recusam gravações sem apagar conteúdo existente.
- O roteamento é composto por regras de palavras/igualdade; não seleciona múltiplos LLMs. O verificador usa aritmética racional limitada, AST permitido e limites de tamanho; não usa `eval`, não aceita chamadas/nomes e não é provador geral.
- `GET /api/status` informa versão, treino como **não medido** e inferência indisponível. `POST /api/generate` valida `{prompt,max_new_tokens}` e responde indisponível (503); não emite uma saída fictícia. Nenhum modelo ou peso é incluído nesta demo.
- Sem autenticação, criptografia da aplicação ou multiusuário: não armazene segredos. Sem CORS permissivo nem dependências remotas. Host só aceita `127.0.0.1`/`localhost` com a porta do servidor; escritas exigem Origin exatamente same-origin, rejeitam `Sec-Fetch-Site: cross-site`, JSON e `Content-Length`. Conexões simultâneas e tempo de requisição são limitados.

As páginas locais **Guia de uso** e **Privacidade e limites** estão disponíveis pela navegação. A interface inclui foco visível para teclado e links para pular ao conteúdo.

## Testes

Execute `python3 -m unittest -v test_demo.py`. Cada teste usa diretório temporário separado, sem inserir dados de teste na memória padrão. A interface usa HTML/CSS/JS locais, sem CDN.
