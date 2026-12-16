# ThermoPower Agent • instalação Windows x64

Versão de piloto 0.7.1-fleet.1. Use primeiro o simulador. A bancada física e o serviço sob a conta do laboratório ainda precisam de validação. O agente é independente do desktop e da sessão do navegador. Não conecte dois programas ao mesmo instrumento.

## Preparar o computador

1. Use um SSD local saudável, horário sincronizado e rede autorizada para o servidor por HTTPS. Não use o pendrive nem Dados-R7 para a fila. Não abra portas de entrada.
2. Confira o SHA-256 do ZIP. Extraia todo o conteúdo para uma pasta de versão protegida em Program Files. Mantenha o executável e a pasta _internal juntos. Use uma pasta separada C:\ProgramData\ThermoPowerAgent com acesso restrito ao administrador e à conta do serviço. Não conceda escrita aos operadores nos binários.
3. No navegador, entre como administrador, cadastre o laboratório, o usuário e a permissão, depois registre um agente. Escolha um identificador de patrimônio único, o modelo e o intervalo. O token é mostrado uma só vez. Não o envie ao suporte.
4. Copie agent.example.json para C:\ProgramData\ThermoPowerAgent\agent.json. Preencha server com a origem HTTPS, uid com o identificador recebido, token com o segredo, equipment com o patrimônio exato, protocol com o perfil e interval_ms com o intervalo em milissegundos. Use UTF-8. A configuração contém um segredo em texto legível e deve ficar protegida por ACL e criptografia do disco. Um certificado interno pode usar o campo ca com o caminho absoluto do arquivo PEM da autoridade confiável. Não desative a validação TLS.
5. Valide no terminal na pasta do executável. Use os comandos abaixo em momentos separados. O segundo permanece em execução.

```powershell
.\ThermoPowerAgent.exe ports
.\ThermoPowerAgent.exe run --config C:\ProgramData\ThermoPowerAgent\agent.json
```

No painel, confirme o agente conectado, inicie uma simulação e verifique a contagem. Desconecte a rede do piloto e restabeleça. Aguarde o escoamento e encerre pelo painel. Confira o histórico e o XLSX. Finalize o processo de teste antes de instalar o serviço.

## Perfis e associação

Use um processo e uma fila por equipamento. A distribuição de serviço registra uma instância por computador. O simulador é o único perfil que produz temperatura e potência juntas neste piloto. São aceitos intervalos de 1 a 60 segundos, com mínimo de 5 segundos para AT4532.

| Perfil | Configuração local adicional |
|---|---|
| simulator | Nenhuma. Use sem equipamento. |
| gpm8213_serial | port, vid, pid e serial_number USB completo. Baud padrão do driver 9600. |
| wh_xl32_modbus | port, vid, pid, serial_number ou location, unit de 1 a 247 e baud conforme o dispositivo. |
| at4532_serial | port fixa confirmada, vid, pid, serial_number ou location, 19200 baud e 8-N-1. |

Use os números decimais e strings exatos exibidos por ports. Para caminhos Windows no JSON, use barras normais ou escape as barras invertidas. Não tente inferir associações pela posição na lista. GPM e WH reutilizam a resolução de identidade dos drivers. Para AT4532 o agente exige coincidência local e mantém o fallback de identificação desativado. Se o equipamento depender de verificação por medição após timeout de IDN, mantenha-o no desktop homologado até validar a associação no agente.

## Inicialização automática e manutenção

Em PowerShell elevado, execute .\install-agent.ps1 na pasta instalada. O script configura as ACLs da pasta dedicada, registra ThermoPowerAgent como serviço automático LocalService e define reinício após falha. Confira o estado com Get-Service -Name ThermoPowerAgent e confira o heartbeat após reiniciar o computador sem login. Teste o acesso dessa conta à COM e ao certificado. Não use a conta de administrador como conta do serviço.

- Para encerrar a aquisição sem rede, execute .\ThermoPowerAgent.exe stop --config C:\ProgramData\ThermoPowerAgent\agent.json. O arquivo STOP bloqueia a coleta. A sincronização continua. Só retire STOP após confirmar encerramento e fila vazia. Uma ordem pendente pode levar alguns segundos. Este comando não desliga o equipamento ensaiado.
- Para exportar o diagnóstico, execute .\ThermoPowerAgent.exe diagnose --config C:\ProgramData\ThermoPowerAgent\agent.json > diagnostico.json. O arquivo informa fila, sequência, estado e interrupções de rede. Os logs locais têm rotação. Não compartilhe agent.json ou a fila.
- Após falha do processo, confira os dados recebidos e use Retomar ou Encerrar. Não apague a fila, seus arquivos WAL e SHM ou o vínculo original. A reserva de 128 MiB suspende a coleta. Libere espaço fora da fila, investigue a saúde do volume e retome explicitamente. Um erro de gravação pode impedir a persistência da leitura em curso.
- Revogar bloqueia a comunicação, inclusive comandos remotos. Para cessar a coleta, encerre antes de revogar ou use STOP localmente. Para renovar, preserve uid e os demais vínculos. Pare o serviço, substitua apenas o token no arquivo protegido e reinicie.
- Para atualizar, encerre o ensaio, aguarde fila zero, pare o serviço, preserve toda a pasta de dados e a versão anterior. Atualize o caminho do serviço para a nova pasta aprovada ou substitua o diretório de binários preservando uma cópia. Reinicie e confira a versão no painel. Não inicie duas instâncias sobre a mesma fila.
