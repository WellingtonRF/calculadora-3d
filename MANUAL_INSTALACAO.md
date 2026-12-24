# Manual de Instalação — Plataforma 3D Inteligente (v3.1.0)

## 1. Requisitos do Computador Servidor (Windows)
- Windows 10 ou Windows 11 (64 bits).
- **Não é necessário instalar Python** ao usar o Instalador ou a Versão Portátil.
- **Ollama** (opcional, recomendado para recursos de IA local): https://ollama.com

## 2. Instalação Padrão no Windows (Recomendado)
1. Execute **`releases/Plataforma3D_Instalador_v3.1.0.exe`**.
2. Confirme a pasta de destino padrão (`%LOCALAPPDATA%\Programs\Plataforma3D`) e as opções desejadas:
   - Criar atalho na **Área de Trabalho**;
   - Criar atalho no **Menu Iniciar**;
   - Iniciar servidor automaticamente ao ligar o Windows (opcional).
3. Ao concluir, clique em **Iniciar Plataforma 3D** (ou use o atalho criado).
4. O navegador abrirá automaticamente em **`http://127.0.0.1:8080`**.

## 3. Versão Portátil (Sem Instalação)
- Execute **`releases/Plataforma3D_Portatil_v3.1.0.exe`** (ou copie-o para um pen drive/pasta).
- Para salvar os dados ao lado do executável portátil, inicie com `--portatil` ou mantenha o arquivo vazio `modo_portatil.flag` na mesma pasta.

## 4. Onde os Dados e Backups São Armazenados (Preservação Garantida)
- **Pasta persistente de dados (instalado):** `%LOCALAPPDATA%\Plataforma3D\dados`
  - Banco de dados SQLite: `%LOCALAPPDATA%\Plataforma3D\dados\plataforma_3d.db`
  - Modelos 3D da Biblioteca: `%LOCALAPPDATA%\Plataforma3D\dados\modelos_3d\`
  - Backups automáticos e manuais: `%LOCALAPPDATA%\Plataforma3D\dados\backups\`
- **Atualizar ou desinstalar o aplicativo NÃO apaga esta pasta**, garantindo preservação de usuários, vendas, produtos, modelos 3D e histórico.

## 5. Acesso de Outros Computadores e Celulares na Mesma Rede (LAN)
1. No computador servidor, consulte o endereço exibido no console ao iniciar ou em **Automações & Backups → Status do Servidor** (ex.: `http://192.168.1.108:8080`).
2. Nos outros computadores/celulares conectados ao mesmo Wi-Fi/roteador, digite esse endereço no navegador e entre com o login individual de cada usuário.
3. Caso o Firewall do Windows bloqueie a porta `8080`, execute no PowerShell como Administrador:
   ```powershell
   .\configurar_inicio_automatico.ps1 -Acao LiberarFirewall
   ```
4. **Segurança:** o serviço Ollama permanece restrito a `127.0.0.1:11434` e **nunca** é exposto à internet.

## 6. Configuração do Ollama Local
1. Instale o Ollama no computador servidor.
2. Baixe um modelo leve (ex.: `llama3.2:3b` ou `qwen2.5:3b`) no terminal:
   ```powershell
   ollama pull llama3.2:3b
   ```
   *(Ou baixe pela aba **Central do Agente IA → Baixar Modelo** como Administrador.)*
3. Em **Central do Agente IA**, selecione o modelo, clique em **Salvar Configuração** e depois em **Testar Comunicação**.
4. Mesmo com o Ollama desligado, todo o sistema financeiro, Estúdio 3D, Garimpo, Radar e gestão funcionam normalmente.

## 7. Desinstalação e Atualização Segura
- **Desinstalar:** pelo Menu Iniciar / **Configurações → Aplicativos → Plataforma 3D Inteligente** (ou executando `Desinstalar_Plataforma3D.exe` na pasta de instalação). Os dados em `%LOCALAPPDATA%\Plataforma3D\dados` são preservados.
- **Atualizar sem perder dados:**
  1. Em **Automações & Backups → Atualizações do Sistema**, clique em **Verificar no GitHub** e depois em **Backup Pré-Atualização**.
  2. Feche o servidor atual e execute o novo instalador sobre a instalação existente.
  3. Em caso de falha, abra **Automações & Backups → Backups** e restaure o backup `pre_update_*`.
