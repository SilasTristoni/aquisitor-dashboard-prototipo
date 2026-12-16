# ThermoPower Monitor • validação do piloto distribuído

16 de dezembro de 2026. Uso interno de engenharia. A versão desktop consolidada permanece separada do piloto.

## Identificação

A master local, origin/master e a tag anotada v0.7.1-r7-hotfix5 apontam para d350532c4055f6ce0634b443eacfb4e7b80b5c41. Integração por avanço direto, publicação atômica da master e da tag e confirmação direta no remoto. O ZIP de 9 de dezembro não foi alterado. A referência anterior b79bf2d continha o Hotfix2. Havia 33 arquivos modificados e 10 novos do conjunto de Hotfixes 3 a 5. Os hashes dos 373 arquivos de origem e dos 44 artefatos recompilados coincidiram com o manifesto. Os 1.163 hashes internos foram verificados.

A branch local feature/distributed-acquisition-architecture contém o servidor e o agente em 91c8d21, o console em f98f57c, a infraestrutura em d7eb8de e o empacotamento em e2b8397. O piloto não foi integrado à master nem publicado no remoto.

| Arquivo | Bytes | SHA-256 |
|---|---:|---|
| ThermoPower-0.7.1-engineering-integrated-r7-hotfix5.zip | 58.622.906 | 1e2acd2cbf060938dca394f436a7659150169a577721e26da6a86b64d1570bcc |
| ThermoPower-Agent-0.7.1-fleet.1-windows-x64.zip | 17.818.968 | d737dd8ad51e3b6f52200415a154149b565345d6c9407ca4931befbad7ecd2ba |
| ThermoPower-Server-0.7.1-fleet.1-linux-compose.zip | 455.319 | e4cffb98c794661485d923234fa53664a44651f3c4c3841a2fdcebebc369cce5 |

O arquivo do servidor contém o código e os arquivos para construir as imagens na VM. A primeira construção requer acesso autorizado aos repositórios de imagens e dependências. O agente contém as dependências Windows, o exemplo sem token válido, o instalador de serviço e o manual. Para reconstruí-lo, crie um ambiente Python 3.13 x64, instale scripts/agent-requirements.txt e execute scripts/package-agent.ps1 com -Python apontando para python.exe e -Output apontando para uma pasta nova.

## Resultados em Windows e PostgreSQL 16 local

| Verificação | Resultado |
|---|---|
| Hotfix5 antes da consolidação | 525 testes de backend e 98 de frontend aprovados. Ruff, lint, TypeScript, builds do desktop e portal e validação do Compose aprovados. |
| Branch distribuída | 533 casos distintos aprovados após rechecagem. Na execução completa, 532 passaram e um teste que usa git show falhou porque a cópia no E não tinha .git. Na árvore original passaram esse caso de compatibilidade do portal e os oito casos de integração distribuída. |
| Migração em processo separado | O primeiro comando revelou carregamento incompleto dos modelos da revisão 0001. A ferramenta passou a carregá-los explicitamente. O comando corrigido passou em SQLite vazio criado pelo Alembic e em base sintética com dados. O teste de subprocesso está incluído na rechecagem. |
| Interface | 100 testes em 29 arquivos. Lint, typecheck, builds desktop, portal e console aprovados. Duas verificações do console repetidas após ajustar a espera do teste React. Vite emitiu aviso de tamanho de pacote. |
| Simulação de múltiplos usuários | Sete agentes sincronizados em paralelo, reenvio concorrente, início conflitante, revogação, retirada de acesso, acesso cruzado e rollback de lote fora de ordem testados. |
| Continuidade | Recibo inválido e resposta perdida após commit, processo encerrado à força, reabertura da fila, retomada explícita, disco limitado, adulteração da fila, associação USB ausente, mudança de COM e ambiguidade simuladas. |
| Duração virtual | Casos de 20 h 01 e 24 h 01 com intervalos de um minuto. Teste adicional com 86.401 amostras simuladas a 1 Hz, de 0 a 86.400 s. 72.001 pendentes às 20 h. Após reinício e reenvio, 86.401 sequências distintas, horários inicial e final e somas conferidos. Gravação acelerada em 500,04 s e sincronização em 126,82 s via transporte local ASGI. |
| Agente Windows extraído | Caminho com espaços, diretório de trabalho externo ao projeto e PATH do Windows. Chrome em 1366 × 768 e 390 × 844. A coleta simulada seguiu com o processo HTTPS desligado. Quatro sequências antes da queda e 33 ao final. PostgreSQL confirmou 33 elétricas, 33 térmicas e 264 valores em oito canais. Fila final vazia. Uma interrupção registrada. |
| Histórico e exportações | PDF e XLSX de ensaio distribuído, lista de sessões importadas e XLSX do acervo gerados. SQLite de origem com SHA-256 inalterado. Dry-run revertido, repetição reconhecida, chaves estrangeiras inválidas e conflitos recusados. |
| Backup | pg_dump e pg_restore em banco separado, com 36 recibos sintéticos e resumos ordenados coincidentes. |
| Infraestrutura | Configuração de ambos os arquivos Compose validada. ZIP do servidor extraído, API importada e interface recompilada. Scripts shell e PowerShell analisados sintaticamente. |

Para repetir a carga acelerada, aponte THERMOPOWER_TEST_POSTGRES_URL para uma instância PostgreSQL descartável em loopback com permissão para criar bancos. Execute python scripts/validate-fleet-offline.py na raiz com as dependências de backend. O roteiro cria e remove somente um banco sintético de nome aleatório. A simulação usa um canal térmico e uma grandeza elétrica. Não mede a autonomia física de um computador durante 24 horas.

## Pendências de homologação

- O agente atende um instrumento por instância e o instalador registra um serviço por computador. A combinação de dois instrumentos físicos em um mesmo ensaio distribuído não foi implementada. Use o desktop para esse cenário. O fallback de identificação do AT4532 permanece desativado no agente.
- O serviço chegou ao despachante do Windows. Uma chamada direta fora do gerenciador retornou o código esperado 1063. Instalação elevada, início sem login, acesso à porta e reinicialização pelo Windows ainda exigem ensaio autorizado.
- O Docker Engine não estava disponível neste ambiente. Faltam execução dos contêineres em Ubuntu, configuração de DNS e certificados corporativos, validação da VPN, aplicação das rotinas de backup na VM e ensaio de restauração com a equipe de infraestrutura. O teste local usou certificado de laboratório, CA explícita no agente e confiança de teste no navegador.
- O painel exibe as últimas 600 sequências e um canal térmico selecionável. Relatórios usam os dados persistidos. O piloto não substitui todos os recursos analíticos e de calibração do desktop.
- Não houve contato com instrumentos reais, migração de cliente, instalação na Britânia ou deploy de produção. Validar o piloto em um laboratório antes de expandir. A atualização do desktop e a migração do banco recuperado dependem de autorização da Britânia.
