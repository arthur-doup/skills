# conversation-handoff

Skill para **Antigravity** que executa um handoff completo de conversas para um novo chat com **0% de perda de contexto** e **95–98% de redução de tokens**.

## Arquitetura (3 Camadas)

- **Tier 0 — Hot Boot (~700–1.400 tokens):** payload estruturado XML/Markdown enviado no 1º turno do novo chat (`goal_and_status`, `immutable_anchors`, `decisions_and_rationale`, `ground_truth`, `open_threads`, `next_action`).
- **Tier 1 — Warm Dossier (0 tokens no boot):** arquivo opcional `dossier.md` salvo em disco para sessões longas/multi-assunto, lido apenas sob demanda.
- **Tier 2 — Cold Forensic Archive (0 tokens no boot):** transcrições originais indexadas por turno/step com busca cirúrgica (`lookup`) inclusive em cadeias multi-hop (`A -> B -> C`).

Inclui também redação determinística de segredos antes de persistir e integração nativa com o `ConversationService` do Antigravity.

## Requisitos

- **Antigravity** instalado
- **Python 3** no `PATH` (usa apenas stdlib, sem dependências externas)

## Instalação

Clone diretamente na pasta de skills globais do Antigravity:

```bash
git clone https://github.com/arthur-doup/conversation-handoff.git ~/.agents/skills/conversation-handoff
```

*(Ou em `~/.gemini/config/skills/conversation-handoff` / `<seu-projeto>/.agents/skills/conversation-handoff`.)*

Para atualizar depois:

```bash
cd ~/.agents/skills/conversation-handoff && git pull
```

## Como usar

- **Handoff do chat atual (Standby — padrão):** `/conversation-handoff`
- **Handoff com execução imediata no novo chat:** `/conversation-handoff --auto`
- **Apenas gerar pacote sem criar chat automaticamente:** `/conversation-handoff --no-spawn`
- **Importar conversa anterior (Cold Export):** `/conversation-handoff from latest` (ou `<id-ou-prefixo>`)
- **Importar handoff salvo no chat atual:** `/conversation-handoff import`
- **Listar handoffs ou conversas recentes:** `/conversation-handoff list`

## Testes

```bash
python scripts/test_handoff_engine.py
```

## Documentação

- [SKILL.md](./SKILL.md) — instruções de execução da skill
- [references/packet-schema.md](./references/packet-schema.md) — schema Tier 0 / Tier 1 e regras anti-perda
- [references/architecture-and-flags.md](./references/architecture-and-flags.md) — flags CLI, encadeamento multi-hop e lookup forense
