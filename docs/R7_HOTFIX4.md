# ThermoPower Monitor 0.7.1 R7 Hotfix4

## Atualização portátil

1. Finalize o ensaio e feche o Hotfix3.
2. Extraia todo o ZIP em uma pasta nova chamada R7-Hotfix4, ao lado das pastas Dados-R7 e R7-Hotfix3.
3. Abra Iniciar-ThermoPower-R7.bat. Confira um ensaio anterior e o estado atual dos equipamentos.
4. Execute Criar-Atalho-ThermoPower.ps1 na pasta nova. Nos próximos usos, abra **ThermoPower** na área de trabalho.

Dados-R7 permanece no mesmo lugar. A atualização a partir do Hotfix3 utiliza o mesmo esquema e dispensa backup integral manual a cada troca de versão. Para bases compatíveis que precisam de migration, o launcher verifica espaço e faz backup consistente antes da alteração. O parâmetro /novo é reservado a instalações novas.

## Inicialização e conservação dos dados

Com um journal pendente, o SQLite do próprio executável pode desfazer uma transação interrompida ao abrir a base para escrita. O programa obtém uso exclusivo para a inicialização e verifica a integridade após detectar indícios de recuperação. Mantenha o pendrive conectado até fechar a aplicação. A recuperação conserva transações confirmadas que a mídia gravou corretamente. Leituras em memória no instante do corte podem se perder.

Se o erro persistir, anote a mensagem, o código de correlação e o caminho do log. Feche outras instâncias, confira a letra da unidade, a proteção de escrita e o espaço disponível. Em caso de falha de integridade ou de entrada e saída, interrompa o uso da mídia e preserve a pasta Dados-R7 completa para o suporte, inclusive os arquivos auxiliares do SQLite.

## Gráficos

A linha liga as leituras válidas nos horários registrados. Os tooltips identificam medições reais, inclusive 0 W. O intervalo entre os pontos pode conter tempo sem aquisição. Os detalhes técnicos de integridade e os diagnósticos continuam disponíveis. Os indicadores de conexão da tela de tempo real mostram a situação atual do equipamento.

## Retorno ao Hotfix3

Finalize o ensaio, feche o Hotfix4 e execute o BAT da pasta R7-Hotfix3 ao lado da mesma Dados-R7. O Hotfix3 usa o mesmo esquema. Em caso de falha de armazenamento, preserve a pasta completa e consulte o suporte antes de reabrir a base. Se quiser usar o atalho, ajuste-o para a versão escolhida.

O pacote Windows não contém credenciais predefinidas do Render. Configurações gravadas no cofre do mesmo usuário Windows podem ser reutilizadas. A candidata requer homologação com os instrumentos e a mídia da instalação.
