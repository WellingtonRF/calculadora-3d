# Manual de Utilização — Plataforma 3D Inteligente (v3.1.0)

## 1. Primeiro Acesso e Login
- Ao abrir `http://127.0.0.1:8080` pela primeira vez, crie a conta principal de **ADMINISTRADOR** (nome, usuário, e-mail e senha com mínimo de 6 caracteres, armazenada com hash **Argon2id**).
- Depois de logado, use **Usuários & Permissões** para cadastrar a equipe nos perfis:
  - **ADMINISTRADOR:** acesso total, usuários, Ollama, automações, backups e aprovação de recomendações.
  - **OPERADOR:** usa calculadora, Estúdio 3D, cadastra produtos, registra vendas e executa pesquisas.
  - **CONSULTA:** visualiza dashboard, produtos, pesquisas, Estúdio 3D (somente leitura/download) e chat IA.

## 2. Módulos do Menu Lateral
1. **Dashboard:** visão executiva com faturamento, lucro líquido, custo de produção, gráfico de vendas reais, produtos mais rentáveis, filamentos mais baratos, oportunidades do Radar, atividades do Agente IA e alertas.
2. **Calculadora 3D:** cálculo completo com filamento, energia automática (Anycubic Kobra X `110 W` / Creality Ender 3 `125 W` + Bandeira ANEEL), mão de obra, depreciação, manutenção, embalagem, perdas, impostos, taxas 2026 (Shopee, TikTok Shop + Frete 6%, ML Clássico/Sem Juros, Pix), precificação pelo peso e matriz de simulação.
3. **Produtos & Vendas:** catálogo persistente no SQLite + registro de vendas reais que alimentam automaticamente o Dashboard e os relatórios.
4. **Estúdio 3D (aba interna):**
   - **Visualizador 3D:** abra `.stl`/`.obj` locais ou da biblioteca, gire com mouse/toque, dê zoom, alterne Wireframe e confira se a peça cabe na mesa da Kobra X ou Ender 3.
   - **Configurador:** gere peças 3D paramétricas sólidas (Organizador, Suporte de Celular, Chaveiro/Placa, Vaso Geométrico).
   - **Editor:** escale X/Y/Z, rotacione (+90° ou livre), espelhe e apoie na mesa (`Z = 0`).
   - **Preparação & Fatiadores:** ajuste impressora, material, camada, infill, suportes, envie para a **Calculadora 3D** ou abra direto em um fatiador detectado no Windows.
   - **Conversor:** converta e baixe em **STL Binário**, **STL ASCII** ou **OBJ**.
   - **IA Ollama:** peça análise técnica de preparação para a peça ativa.
   - **Biblioteca:** salve, reabra, baixe ou exclua modelos 3D no servidor.
5. **Garimpo de Filamentos:** busca preços reais em lojas públicas brasileiras (3D Lab, 3D Fila e web RSS) com ranking por `R$/kg`, economia estimada e link direto.
6. **Radar de Produtos 3D:** analisa categorias reais com links públicos e cálculo real de margem/lucro, separando evidências observadas de estimativas.
7. **Notificações:** alertas filtráveis por categoria e prioridade (filamentos baratos, margens baixas, relatórios, Ollama).
8. **Central do Agente IA:** status do Ollama, seleção/download de modelos, teste de comunicação, relatórios diários/semanais e aprovação de recomendações pendentes.
9. **Automações & Backups (Admin):** configuração de intervalos das rotinas, criação/restauração de backups SQLite, verificador de atualizações e logs de auditoria.

## 3. Chat Flutuante com o Agente IA
- Clique em **`💬 Agente IA`** no canto inferior direito em qualquer tela para fazer perguntas sobre lucros, produtos, filamentos e oportunidades conforme as permissões da sua conta.

## 4. Iniciar e Parar o Servidor
- **Pelo Menu Iniciar / Área de Trabalho:** abra **Plataforma 3D Inteligente** para iniciar; feche a janela do console (`Ctrl+C`) ou execute `parar_plataforma_3d.bat` para encerrar com segurança.
