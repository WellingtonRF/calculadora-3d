# Plataforma 3D Inteligente — Documentação Técnica e Operacional (v3.3.0)

## 1. Arquitetura Implementada
O sistema evolui a calculadora existente preservando **100%** dos arquivos e regras anteriores (`calculadora_impressao_3d (1).py`, `app_web_celular/`, `Calculadora3D.exe`):

- **`plataforma_3d/database.py`** — Banco SQLite persistente em modo WAL (`dados/plataforma_3d.db`) com 18 tabelas (incluindo `estudio_modelos`, `ia_memoria` e `ia_feedback`), trava de **Administrador Único**, migração automática de dados legados e backup online consistente (`dados/backups/`).
- **`plataforma_3d/security.py`** — Hash de senhas com **Argon2id** (`argon2-cffi`, fallback `scrypt`), tokens de sessão 256-bit armazenados em SHA-256, cookies `HttpOnly; SameSite=Lax`, proteção CSRF, bloqueio contra força bruta (5 tentativas = 15 min), rate limiting por IP e controle RBAC (`ADMINISTRADOR`, `OPERADOR`, `CONSULTA`).
- **`plataforma_3d/calculator.py`** — Motor integrado ao legado (Shopee out/2026, TikTok Shop 2026 + Frete 6% teto R$ 50 + Afiliado, ML Clássico/Premium, Venda Direta, Anycubic Kobra X 110 W, Creality Ender 3 125 W, ANEEL/Dólar/IPCA) acrescido de mão de obra, manutenção separada, rentabilidade por hora (R$/h), ROI e simulação matricial.
- **`plataforma_3d/ollama_agent.py`** — **IA Local REAL via Ollama** (`qwen2.5:0.5b` rápido para 4 GB RAM + `qwen2.5:1.5b` opcional), zero respostas simuladas, pesquisa web real integrada, aprendizado contínuo persistente (RAG local em SQLite + ensino direto + feedback `👍/👎`) e política estrita de capacidade **100% Administrador / 70% Usuários** validada no servidor.
- **`plataforma_3d/research_engine.py`** — **Garimpo Inteligente de Filamentos** (APIs públicas 3D Lab e 3D Fila + Busca Web RSS), **Radar de Produtos Vencedores** (Busca Web RSS + Google Trends BR + calculadora real + parecer Ollama) e **Pesquisa Web Real** (Bing RSS + DuckDuckGo) com consolidação automática de aprendizado na memória da IA.
- **`plataforma_3d/studio_engine.py`** — **Estúdio 3D** integrado como aba interna (Visualizador 3D, Configurador paramétrico, Editor, Conversor STL/OBJ, Preparação, integração com fatiadores Windows e análise via Ollama real).
- **`plataforma_3d/scheduler.py`** — Agendador em segundo plano configurável (filamentos, radar, indicadores, rentabilidade, relatórios diário/semanal, saúde do Ollama e backup automático).
- **`plataforma_3d/server.py` + `plataforma_3d/static/`** — Servidor HTTP multiusuário em rede local + Dashboard executivo responsivo com chat flutuante IA.

## 2. Como Iniciar e Parar o Servidor
- **Iniciar:** dê dois cliques em `iniciar_plataforma_3d.bat` (ou execute `python plataforma_3d_server.py --host 0.0.0.0 --porta 8080`).
- **Parar:** feche a janela do console (`Ctrl+C`) ou execute `parar_plataforma_3d.bat`.

## 3. Endereços de Acesso (Local e Rede Local)
- **Neste computador servidor:** `http://127.0.0.1:8080`
- **De outros computadores, tablets ou celulares na mesma rede Wi-Fi/LAN:**
  `http://192.168.1.108:8080` *(confira o IP exibido no console ao iniciar o servidor ou na aba Automações & Backups → Status do Servidor)*.
- **Firewall do Windows (se outros dispositivos não conseguirem abrir):** abra o PowerShell como Administrador e execute:
  ```powershell
  .\configurar_inicio_automatico.ps1 -Acao LiberarFirewall
  ```

## 4. Inicialização Automática no Windows
Para iniciar o servidor automaticamente ao ligar o computador:
```powershell
.\configurar_inicio_automatico.ps1 -Acao Instalar
```
Para verificar ou remover:
```powershell
.\configurar_inicio_automatico.ps1 -Acao Status
.\configurar_inicio_automatico.ps1 -Acao Remover
```

## 5. Como Verificar e Configurar o Ollama
1. Confirme no terminal se o Ollama está ativo: `ollama list`
2. Para instalar um modelo leve recomendado para uso local (sem sobrecarregar o PC):
   ```powershell
   ollama pull llama3.2:3b
   ```
   *(Alternativas leves: `qwen2.5:3b` ou `gemma3:4b`. Você também pode iniciar o download diretamente pela aba **Central do Agente IA** como Administrador.)*
3. Na aba **Central do Agente IA**, selecione o modelo instalado, clique em **Salvar Configuração** e depois em **Testar Comunicação**.

## 6. Cadastro e Recuperação de Usuários
- No **primeiro acesso**, a própria tela inicial solicita a criação do primeiro **ADMINISTRADOR** (sem senhas padrão fracas).
- Depois de logado como Administrador, abra **Usuários & Permissões** para cadastrar contas nos perfis `ADMINISTRADOR`, `OPERADOR` ou `CONSULTA`, ativar/desativar contas ou realizar a **redefinição administrativa de senha** (que invalida imediatamente sessões antigas e registra o evento no log de auditoria).

## 7. Pesquisas Automáticas e Backups
- **Automações:** na aba **Automações & Backups**, o administrador liga/desliga cada rotina, define o intervalo em minutos e pode acionar **Rodar** manualmente.
- **Backup e Restauração:** na mesma aba, clique em **Criar Backup Agora** para gerar uma cópia consistente em `dados/backups/plataforma_3d_AAAAMMDD_HHMMSS_*.db`. Para restaurar, clique em **Restaurar** ao lado da cópia desejada (o sistema gera automaticamente um backup `pre_restore` antes de restaurar).

## 8. Itens Dependentes de Configuração Externa
- **Modelos do Ollama:** o serviço Ollama está instalado e online, mas exige baixar pelo menos 1 modelo (`ollama pull llama3.2:3b` ou pela interface) para gerar respostas por LLM.
- **Acesso pela rede LAN (outros aparelhos):** pode exigir liberar a porta `8080` TCP no Firewall do Windows (perfil Privado) usando o script acima.
- **Acesso externo via Internet (fora do Wi-Fi local):** não habilitado por padrão por segurança; caso deseje futuramente, recomenda-se usar túnel seguro com HTTPS (ex.: Cloudflare Tunnel ou Tailscale) mantendo login + senha ativos.
