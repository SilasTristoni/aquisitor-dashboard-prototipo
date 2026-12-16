# ThermoPower Monitor 0.7.1 — R7 Hotfix3

## Intervalos do ensaio

Em Tempo real ou Nova sessão, selecione as fontes e configure o intervalo elétrico e o térmico. A opção inicial usa o cadastro do equipamento. Para aplicar um único período, marque **Usar o mesmo intervalo nas duas fontes** e confira o valor antes de iniciar. Para o primeiro ensaio de bancada, sugerimos GPM-8213 em 1 s e WH-XL-32 em 3 s. O instrumento térmico conclui a varredura dos 32 canais antes de iniciar a próxima. A duração observada pode exceder o período selecionado.

O relatório e o diagnóstico de sessões novas registram os intervalos por equipamento. No diagnóstico, consulte o ID do ensaio em `session-summary.json`. A cadência do instrumento em espera pode ser diferente. Os relatórios de ensaios anteriores continuam utilizando a informação disponível na época da coleta.

Na tela de operação, os cartões mostram o estado atual das fontes. Passe o cursor sobre a curva para consultar um intervalo sem aquisição. No histórico e nos relatórios, abra os detalhes de integridade para consultar a cobertura por fonte. O PDF detalha os intervalos na seção **Qualidade e rastreabilidade** quando essa opção está habilitada.

## Atualização portátil

1. Finalize o ensaio ou use a opção de encerramento controlado. Feche a instância anterior e aguarde a saída do executável.
2. Extraia o ZIP em uma **nova pasta** ao lado da versão anterior, mantendo a pasta existente **Dados-R7** na estrutura descrita em **PORTABLE_WINDOWS.md**.
3. Execute **Iniciar-ThermoPower-R7.bat**. Confira os usuários, históricos e equipamentos conhecidos. O parâmetro `/novo` destina-se à criação deliberada de uma instalação.
4. Para redirecionar o atalho, execute **Criar-Atalho-ThermoPower.ps1** na pasta da nova versão. Mantenha a candidata anterior disponível.

A atualização do Hotfix2 para o Hotfix3 utiliza o mesmo esquema. O procedimento dispensa cópia manual integral a cada atualização. Instalações antigas que exijam migration passam pela proteção de backup pré-migration existente. O pacote Windows não contém credenciais predefinidas do Render. A configuração externa salva no cofre do mesmo usuário Windows pode ser reutilizada.

## Gravação e recuperação

Os commits continuam usando SQLite com sincronização FULL e o modo de journal já instalado. Uma espera transitória por lock permite continuar enfileirando leituras até o limite da fonte, tipicamente 100 com a configuração padrão. Se a fila atingir o limite, a fonte aguarda a gravação. Em falta de espaço ou falha persistente, verifique o diagnóstico de armazenamento e libere espaço antes de retomar. Ao finalizar, aguarde a confirmação da gravação dos lotes aceitos antes de remover o pendrive.

Depois de uma queda de energia, reabra pelo mesmo inicializador. Confira as contagens gravadas e escolha retomar ou encerrar o ensaio interrompido. A recuperação preserva o que chegou a commit. As amostras que estavam somente na memória podem ter sido perdidas. O software preserva as lacunas e os timestamps.

## Homologação pendente na Britânia

Com os instrumentos já conectados, execute ensaios consecutivos em 1 s/1 s, 2 s/2 s e 1 s/3 s. Confira os intervalos configurados e observados por fonte no PDF e no diagnóstico depois de finalizar. Compare P95, P99, maior intervalo, contagens, pico da fila e ocorrências de fila cheia. Faça também um ensaio prolongado usando o pendrive de produção. Reserve os testes de corte de energia para uma instalação de bancada com dados descartáveis.
