# Preset de Constantes Globais n8n

Documento base para criar a credencial/global constants do Community Node do n8n.

## Objetivo

Centralizar valores que mudam por ambiente, evitando ajustes repetidos em vários nós.

## Regras de uso

- Use constantes globais para infraestrutura compartilhada, IDs, filas, horários, tags, templates, campos customizados.
- Não coloque segredos aqui. Tokens, API keys, senhas e credenciais ficam nas credenciais nativas do n8n (a não ser que não exista uma específica para aquele exemplo).
- Não coloque valores que são parte do contrato fixo do sistema, ou que são padrões, como URL de HTTP.
- Não coloque regra de negócio condicional em constante global.
- Quando uma constante mudar, revise os workflows que consomem a chave antes de ativar em produção.
- Quando for criar um nó de globals, padronize os nomes:
  - `Globals - Compartilhadas`
  - `Globals - CS Pipeline`
  > Cada caso vai ser diferente, mas precisa ter o nome do nó e da credentials (a credencials não deixa colocar caracteres diferentes, tipo o `-`).
- Reutilize os nomes para evitar quebrar referências por nome entre workflows.

### Exemplo de Nó Global Community

> Não copie e cole ele, é só um exemplo de estrutura

```json
{
  "nodes": [
    {
      "parameters": { "putAllInOneKey": false },
      "type": "n8n-nodes-globals.globalConstants",
      "typeVersion": 1,
      "position": [x, y],
      "id": "hash",
      "name": "Globals CS",
      "credentials": {
        "globalConstantsApi": { "id": "id_credential", "name": "Globals CS - Pipeline Funis" }
      }
    }
  ],
  "connections": {
    "Globals CS": { "main": [ [] ] }
  },
  "pinData": {},
  "meta": { "templateCredsSetupCompleted": true, "instanceId": "hash_id" }
}
```
