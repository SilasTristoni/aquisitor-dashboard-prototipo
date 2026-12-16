# ThermoPower distribuído • contrato v1 e plano incremental

A base estável é a tag v0.7.1-r7-hotfix5, d350532c4055f6ce0634b443eacfb4e7b80b5c41.
A árvore do pacote de 09/12 foi conferida por SHA-256. Os 373 arquivos de origem e os 44 artefatos do frontend coincidiram. O commit da etiqueta reúne também as alterações que ficaram locais após o Hotfix2.

## Dependências e limites

O desktop mantém app.main, o ciclo de vida de AcquisitionService, a recuperação de SessionRecovery e o esquema Alembic 0015. Seu método _write_batch abre uma sessão de banco própria. Chamá-lo dentro de uma confirmação remota permitiria confirmar apenas metade de uma transação. O servidor usa as mesmas entidades MeasurementSession, SessionDevice, ElectricalSample, TemperatureSample e respectivos canais em uma única transação junto com o recibo. O mecanismo de relatórios continua sendo PeriodReportDataService. O servidor tem uma entrada FastAPI independente, com uma lista explícita de rotas. Os endpoints globais de consulta e controle serial do desktop não são publicados.

O agente consome DeviceAdapter e DeviceReading diretamente. O processo não carrega a interface nem necessita de credenciais do PostgreSQL. O perfil local fixa identidade e parâmetros. O servidor nunca especifica uma porta, caminho, linha de comando ou código. O vínculo inicial é de um instrumento por agente. Um simulador pode produzir as duas grandezas. Instrumentos distintos usam agentes distintos. Acesso serial permanece exclusivo pelo sistema operacional.

## Contrato HTTPS de saída

- O navegador usa o JWT existente em /api/v1/auth e as rotas /api/v1/fleet. Administradores provisionam laboratórios, acessos e agentes. Operadores vinculados podem comandar, visualizadores vinculados podem consultar. O laboratório vem da associação persistida.
- O agente recebe UUID e credencial aleatória individual. O servidor guarda o resumo criptográfico. O agente faz POST em /api/v1/fleet/agents/{id}/heartbeat com versão, identidade, estado, fila, capacidade e diagnóstico. A resposta é uma ordem tipada com o identificador do ensaio. A sondagem funciona atrás de NAT. A expiração da presença não libera o equipamento.
- A sequência começa em 1 por ensaio. POST em /api/v1/fleet/agents/{id}/batches envia um prefixo ordenado da fila. Identidade lógica por ensaio e sequência, verificação pelo SHA-256 do conteúdo. Mesmo conteúdo já confirmado retorna sucesso. Divergência ou salto interrompe o lote inteiro. Um bloqueio de linha serializa alterações do agente no PostgreSQL. O servidor devolve o recibo após commit. A fila só remove o prefixo confirmado.
- Perda de rede não interrompe a leitura. SQLite local com sincronização integral grava leitura e contador juntos. Falta de espaço interrompe a coleta com alarme. Reinício exige retomada autorizada, sem repetição automática de uma ordem antiga. Encerramento aguarda o escoamento da fila. Revogação impede novos comandos e envios, mas não apaga a fila. Parada emergencial local continua disponível.
- Relógios precisam de NTP. Ordenação usa sequência, análise usa os horários originais. Falhas de USB não produzem amostras. O gráfico de acompanhamento é limitado, relatórios usam a série persistida.

## Etapas e riscos

1. Validar uma fonte simulada, perda de rede, reenvio idempotente e gráfico no navegador. Verificar que a perda do recibo não duplica o lote.
2. Validar isolamento, controle concorrente, auditoria e exportações. Simular sete agentes e interrupções longas. Monitorar espaço e taxa de escoamento antes de ampliar a instalação.
3. Importar uma cópia sintética 0015 em esquema PostgreSQL isolado por origem. Conservar IDs e referências sem fundir contas de bancos diferentes. Validar contagens e recuperação por backup.
4. Empacotar o agente e preparar HTTPS, VM e serviço. Validar primeiro em laboratório piloto, depois expandir com autorização. A mídia local e o servidor podem falhar simultaneamente. Usar SSD saudável e cópias externas testadas. Não há garantia para uma leitura ainda não confirmada pelo disco.

## Referência de integração

A URL comum é /api/v1/fleet. Todas as rotas de coleção aceitam offset, com páginas de 50. O gráfico é uma janela móvel com até 600 sequências confirmadas e um canal de temperatura selecionável. O eixo X usa o horário real de recepção. A interface atualiza o gráfico a cada 3 segundos e a lista de agentes a cada 5 segundos. A API OpenAPI do servidor descreve os tipos de entrada. O token humano e o token do agente são enviados em Authorization com o esquema Bearer e não são intercambiáveis.

| Método e caminho | Entrada e efeito |
|---|---|
| POST /labs | name. Cria laboratório e evento de auditoria. |
| PUT /labs/{lab}/members/{member}?enabled=true | Concede acesso ao laboratório. Use false para retirar. Administradores têm escopo global. |
| POST /agents | lab, equipment, protocol e interval_ms. Retorna id e token uma vez. |
| POST /agents/{id}/credentials/rotate ou revoke | Invalida imediatamente o token anterior no servidor. |
| POST /agents/{id}/control/start, stop ou resume | name. O início requer presença em até 30 segundos. A retomada exige interrupção confirmada. |
| POST /agents/{id}/heartbeat | Perfil, versão, run, generation, state, pending, free_bytes, last_seq, outages e port. Retorna action, run e generation. |
| POST /agents/{id}/batches | run e samples com 1 a 100 mensagens DeviceReading, cada uma com seq positiva. Retorna receipt. |
| GET /labs/{lab}/agents, runs, audit ou archive | Equipamentos, sessões sincronizadas, auditoria e acervo importado. |
| GET /runs/{run}/chart?channel=1 | Valores confirmados por sequência, com hora, watts e graus Celsius. |
| GET /runs/{run}/pdf ou xlsx | Exportação do ensaio a partir das leituras persistidas até a consulta. |
| GET /labs/{lab}/archive/{run}/pdf ou xlsx | Relatório do acervo. A consulta usa sessão de banco separada para preservar identificadores coincidentes. |

O agente valida a resposta de controle com uma enumeração fechada. A ordem de retomada incrementa generation. Um comando start repetido da geração anterior não reinicia um processo interrompido. Sob indisponibilidade, as retentativas começam em 1 segundo e dobram até 60 segundos. Os períodos de falha de sincronização permanecem na tabela local outages. O servidor registra transições e o contador. A presença pode ficar desatualizada entre duas mensagens. Em particular, um status offline não prova perda física do equipamento.

O resumo do recibo usa SHA-256 sobre JSON UTF-8 ordenado por chave, sem espaços, após a validação do contrato compartilhado em wire.py. A transação inclui os dados de origem, valores normalizados, canais, sequência e resumo de cada amostra. Uma resposta de erro de autenticação, divergência de conteúdo, corpo inválido, timeout ou recibo incorreto conserva a fila. Nunca limpe a fila para corrigir um conflito. O servidor rejeita lacunas de sequência sem sintetizar amostras. As interrupções reais de tempo permanecem representadas nos horários originais.

Os relatórios de um ensaio em andamento podem não incluir dados ainda pendentes de envio. Para o resultado final aguarde o estado Finalizado. Os horários de início e término da sessão são os momentos de comando e confirmação no servidor. Eles podem diferir dos horários da primeira e da última leitura. O modo piloto usa os valores informados pelo driver, sem perfis de correção térmica por canal configuráveis remotamente. A validação da calibração e do mapeamento local é obrigatória antes de qualquer uso metrológico.
