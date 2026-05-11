# Examples

`cs-pipeline/` preserva o material real usado para desenhar esta ferramenta:

- `n8n-workflows/`: workflows JSON e estrutura local existente.
- `context/`: contexto de negócio e documentação antiga do projeto.
- `global/`: constantes e exemplos de ambiente.
- `infra/`: SQL e artefatos de infraestrutura usados pelo projeto.
- `n8n-agent.json`: config de referência para usar o kit neste projeto.
- `.n8n-agent/examples/`: biblioteca TOON sanitizada gerada a partir dos workflows de referência.

Arquivos sensíveis como `env.json` e `n8nac-config.json` ficam ignorados pelo `.gitignore`.
