# Manual de Utilização — Plataforma 3D Inteligente (v3.3.0)

## 1. Primeiro Acesso e Login (Administrador Único)
- Ao abrir `http://127.0.0.1:8080` pela primeira vez, crie a conta principal de **ADMINISTRADOR** (nome, usuário, e-mail e senha com mínimo de 6 caracteres, armazenada com hash **Argon2id**).
- **Trava de Administrador Único:** apenas a conta principal pode ser `ADMINISTRADOR`.
- Depois de logado, use **Usuários & Permissões** para cadastrar a equipe nos perfis:
  - **ADMINISTRADOR (IA 100%):** acesso total ao sistema, dados financeiros completos, usuários, Ollama, automações, backups, aprovação de recomendações e base de memória completa (`COMPARTILHADO` + `ADMIN_ONLY`).
  - **OPERADOR (IA 70%):** usa calculadora, Estúdio 3D, cadastra produtos, registra vendas, executa pesquisas e usa a IA no modo operacional (sem acesso a faturamento global, lucro líquido da empresa, memórias privadas ou configurações do servidor).
  - **CONSULTA (IA 70%):** visualiza dashboard, produtos, pesquisas, Estúdio 3D (somente leitura/download) e chat IA operacional.

## 2. IA Local Real (Ollama) — Pesquisa + Aprendizado Contínuo + 100% / 70%
- **Zero simulações:** todas as respostas da IA são geradas localmente pelo modelo real instalado no Ollama (`qwen2.5:1.5b` padrão de alta qualidade ou `qwen2.5:0.5b` ultraleve, ambos otimizados para 4 GB de RAM).
- **Pesquisa Profunda Multi-IA (Melhor Valor & Acessibilidade):** na **Central do Agente IA** (ou pelo chat), a IA pesquisa livremente em múltiplas fontes reais (**APIs 3D Lab, 3D Fila, 3D Prime + Bing RSS + DuckDuckGo + Google News BR**), ranqueia **🏆 Melhor Valor** e **🚚 Melhor Acessibilidade** (estoque confirmado, loja BR confiável, entrega/pagamento) sem inventar preços e grava o aprendizado automaticamente.
- **IAs Colaboradoras (Multi-IA — exclusivo 100% Administrador):** na **Central do Agente IA**, você pode conectar outras inteligências (**Google Gemini**, **Groq**, **OpenRouter**, **OpenAI** ou outro **Ollama na rede**) para ampliar a pesquisa e destilar conhecimento permanente para a sua IA local.
- **Auto-Aprendizado Empírico & Memória (`ia_memoria`):**
  - A IA aprende automaticamente com pesquisas profundas, **Garimpo de Filamentos**, **Radar de Produtos** e **Relatórios**, e você pode clicar em **`🧠 Consolidar Padrões Reais Agora`** para extrair padrões reais de fornecedores, produtos e vendas.
  - Você pode ensinar diretamente no chat digitando **`aprenda que ...`** ou **`lembre que ...`**, ou pela tabela **Cérebro & Aprendizado Contínuo** na **Central do Agente IA**.
  - Em cada resposta do chat, clique em **`👍`** ou **`👎 Corrigir`** para corrigir a IA — a correção vira aprendizado imediato (para o Admin) ou vai para aprovação administrativa (para usuários 70%).
- **Política 100% Administrador vs 70% Usuários (validada no servidor):**
  - **Administrador (100%):** orçamento completo de contexto/tokens, até 4 fontes web por consulta, acesso a faturamento/lucro/margens reais, ensino imediato e memórias privadas `ADMIN_ONLY`.
  - **Usuários (70%):** 70% do orçamento de resposta/contexto, até 2 fontes web operacionais, acesso técnico/operacional e bloqueio estrito dos 30% financeiros/administrativos.

## 3. Módulos do Menu Lateral
1. **Dashboard:** visão executiva com faturamento, lucro líquido, custo de produção, gráfico de vendas reais, produtos mais rentáveis, filamentos mais baratos, oportunidades do Radar, atividades do Agente IA e alertas.
2. **Calculadora 3D:** cálculo completo com filamento, energia automática (Anycubic Kobra X `110 W` / Creality Ender 3 `125 W` + Bandeira ANEEL), mão de obra, depreciação, manutenção, embalagem, perdas, impostos, taxas 2026 (Shopee, TikTok Shop + Frete 6%, ML Clássico/Sem Juros, Pix), precificação pelo peso e matriz de simulação.
3. **Produtos & Vendas:** catálogo persistente no SQLite + registro de vendas reais.
4. **Estúdio 3D (aba interna):** Visualizador 3D, Configurador Paramétrico, Editor de malha, Preparação + Fatiadores Windows, Conversor STL/OBJ, Assistente IA real e Biblioteca persistente.
5. **Garimpo de Filamentos:** busca preços reais em lojas públicas brasileiras (3D Lab, 3D Fila e web RSS) com ranking por `R$/kg` e aprendizado automático na IA.
6. **Radar de Produtos 3D:** analisa categorias reais com links públicos, cálculo financeiro real e parecer do Ollama.
7. **Notificações:** alertas filtráveis por categoria e prioridade.
8. **Central do Agente IA:** conexão Ollama, política 100%/70%, Cérebro & Memória Persistente, relatórios automáticos e aprovação de recomendações.
9. **Automações & Backups (Admin):** intervalos das rotinas, criação/restauração de backups SQLite, verificador de atualizações no GitHub e logs de auditoria.

## 4. Iniciar e Parar o Servidor
- **Pelo Menu Iniciar / Área de Trabalho:** abra **Plataforma 3D Inteligente** para iniciar; feche a janela do console (`Ctrl+C`) ou execute `parar_plataforma_3d.bat` para encerrar com segurança.
