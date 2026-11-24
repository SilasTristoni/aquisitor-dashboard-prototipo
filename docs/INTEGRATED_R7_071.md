# ThermoPower Monitor 0.7.1 r7

Esta candidata adiciona o WH-XL-32 ao sistema térmico da R6. Consulte **PORTABLE_WINDOWS.md** antes de abrir o aplicativo, sobretudo para escolher entre os históricos R5 e R6. O **Manual do Usuario.pdf** acompanha o executável.

**WH_XL32_MODBUS.md** descreve cadastro, associação, diagnóstico e funcionamento. O esquema do banco permanece na revisão 0015. R5 fornece o histórico de disponibilidade, R6 acrescenta recuperação de sessão e R7 reutiliza esses mecanismos para aquisição com o WH. O manual de recuperação está em SESSION_RECOVERY_071.md.

## Homologação pela operadora

1. Confira a etiqueta, modo Modbus, °C, baud, endereço, COM e a posição física dos 32 canais. Conserve uma foto do painel com horário.
2. Execute diagnóstico individual. Compare CH1, CH25, CH32 e demais posições com o painel. Altere somente uma ponteira de sensor por vez e verifique a posição. Registre a resposta de sensor aberto, valores negativos e faixa elevada quando disponíveis.
3. Compare o modo agrupado opcional e meça a duração total das varreduras. Guarde o JSONL fora do pacote.
4. Abra o monitor via BAT, associe o WH e conecte junto ao GPM. Inicie ensaio de teste. Compare o gráfico e os arquivos exportados com as leituras do painel.
5. Desconecte apenas a fonte térmica e confira a continuidade elétrica e a lacuna térmica. Reconecte e confira o identificador e a sequência da sessão. Teste pausa, retomada e encerramento.
6. Em base de homologação, verifique recuperação após interrupção, espaço livre, estabilidade por 20–24 horas e exportação final. Teste queda elétrica somente em bancada apropriada com cópia de segurança. Registre firmware, associação, tempos e resultados antes de aprovar para produção.
