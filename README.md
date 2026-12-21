# skills

Repositório central de skills customizadas para o **Google Antigravity**.

## Skills disponíveis

| Skill | Descrição |
| :--- | :--- |
| [conversation-handoff](./skills/conversation-handoff) | Handoff completo de conversas para um novo chat com 0% de perda de contexto e 95–98% menos tokens (Hot/Warm/Cold + multi-hop + redação de segredos). |

## Como instalar

Clone o repositório e copie (ou crie symlink) da skill desejada para `~/.agents/skills/`:

```bash
git clone https://github.com/arthur-doup/skills.git
```

### Instalar uma skill (PowerShell)
```powershell
Copy-Item -Recurse .\skills\skills\conversation-handoff "$env:USERPROFILE\.agents\skills\conversation-handoff"
```

### Instalar uma skill (macOS / Linux)
```bash
cp -r ./skills/skills/conversation-handoff ~/.agents/skills/conversation-handoff
```
