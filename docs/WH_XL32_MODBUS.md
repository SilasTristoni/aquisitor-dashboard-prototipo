# WH-XL-32 · Modbus RTU

A etiqueta WH-XL-32, o painel WH-X MUX TEMP recorder, o firmware V10.4 e os registros de bancada identificam o instrumento observado. O mapeamento é experimental. O conversor CH340 (1A86:7523) identifica somente a interface USB.

| Instrumento | Comunicação | Associação e leitura |
| --- | --- | --- |
| WH-XL-32 | Modo Modbus, RTU 19200 8-N-1, endereço 1 por padrão | Seleção manual. Consulta binária 03 nos registradores térmicos. |
| AT4532 | TCP-32, CP936, 19200 8-N-1 | Perfil Applent e trigger Celsius validados para esse modelo. |

No WH selecione **SETUP → Mode → Modbus**. Confira no painel a unidade °C, endereço e baud. Feche Instrument V1.8.7 e outros programas na COM. Em **Equipamentos → Novo equipamento**, selecione WH-XL-32, nome, COM, baud e endereço. Também é possível cadastrar sem porta e depois associar explicitamente uma porta detectada. Use um cadastro novo. Caso a COM esteja reservada pelo AT4532 cadastrado por engano, encerre a aquisição, desconecte e arquive o cadastro anterior. Os ensaios anteriores conservam a referência original. A porta pode mudar ao trocar de USB. Confira a nova associação e o modelo da etiqueta.

**Testar em etapas** verifica a leitura. Com a fonte já conectada, o teste consulta o estado do leitor ativo. Em Tempo real selecione o novo equipamento como fonte térmica e, se desejado, GPM-8213 como fonte elétrica.

## Protocolo e rastreabilidade

Função 03, offset PDU 18 + 20 × (canal − 1), dois registradores. CH1 = 18, CH25 = 498, CH32 = 638. CRC16 Modbus inicial FFFF, polinômio refletido A001, byte baixo primeiro. Dados Float32 em ordem CDAB. O frame 01 03 02 00 02 39 85 tem CRC válido e confirma uma resposta, sem identificar modelo.

| Dados de bancada (HEX) | Float32 decodificado | Tratamento |
| --- | ---: | --- |
| 31 57 41 B8 | 23,024091720581055 | °C |
| A9 DC 41 B8 | 23,08293914794922 | °C |
| 4F 80 47 C3 | 99999 | Possível OPEN, valor nulo |

Os 24 primeiros canais aparentavam OPEN no ensaio informado. CH25 apresentou 89,37 °C. NaN, infinito e valores fora do intervalo defensivo do produto ficam indisponíveis. Os limites são −270 a 1800 °C. O timestamp da amostra corresponde ao recebimento da varredura completa. Os canais são consultados em sequência. Uma falha de transporte ou protocolo descarta a varredura inteira. Não há repetição de valores anteriores.

As capturas 01 84 02 09 80 97 e 01 83 02 10 F0 9C têm seis bytes. O CRC confere sobre os quatro primeiros bytes de cada captura; o corpo tem um byte a mais que a exceção convencional. O parser rejeita ambas e diferencia exceções convencionais com CRC válido. A causa do sexto byte exige nova captura temporizada. A operação consulta somente a função 03. Uma consulta aguardando dados tem prazo de 2 s. O leitor usa trabalho serial fora do event loop e recuperação com esperas limitadas a 8 s.

## Diagnóstico de bancada

Feche o monitor e Instrument. No PowerShell, dentro da pasta extraída, execute `./diagnose-wh-xl32.ps1` para listar portas. Use, por exemplo, `./diagnose-wh-xl32.ps1 -Port COM4 -Unit 1 -Baud 19200 -Duration 30`, ajustando a porta ao Windows local. O EXE empacotado usa o mesmo driver em modo diagnóstico sem abrir a interface ou banco da aplicação. A saída JSONL registra tempos por consulta, varredura, valores e qualidade. Sem duração, executa uma varredura. Duração máxima solicitável de uma hora; a última varredura pode acabar depois do prazo.

A referência de produção faz 32 consultas individuais. Para caracterizar agrupamento em bancada, use explicitamente `-Grouped`. O diagnóstico lê no máximo cinco canais por bloco, valida tamanho e CRC e abandona os agrupamentos após falha. Meça tempo e compare todos os canais entre as duas estratégias antes de propor qualquer mudança de padrão. A meta de 1–3 s precisa ser medida no instrumento.

Porta ausente requer conferir enumeração e driver CH340. Acesso negado requer conferir permissões e processos com a COM aberta. Timeout requer conferir modo, endereço, baud e cabos. Falhas de CRC ou bytes adicionais exigem conferir parâmetros, exclusividade e captura. Todos OPEN com frames válidos permite conexão e indica ausência de temperaturas utilizáveis.
