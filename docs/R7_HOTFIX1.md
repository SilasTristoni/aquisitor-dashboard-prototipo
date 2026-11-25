# ThermoPower Monitor 0.7.1 R7 Hotfix1

## Atualização na Britânia

1. Finalize o ensaio, feche a R7 e confirme que o processo encerrou. Preserve os backups existentes. Com a aplicação fechada, faça uma cópia consistente de Dados-R7 antes de atualizar.
2. Extraia **todo** o ZIP para uma pasta nova, por exemplo `D:\Thermo Power\R7-Hotfix1`. Mantenha a pasta existente `D:\Thermo Power\Dados-R7` ao lado dela. O Hotfix1 usa a revisão 0015 já presente na R7.
3. Abra **Iniciar-ThermoPower-R7.bat**, sem argumentos, dentro de R7-Hotfix1. Confira o caminho mostrado para `Dados-R7\data\thermopower.db`. Se ele estiver ausente, o inicializador interrompe a atualização. A opção `/novo` é exclusiva para uma instalação nova intencional.
4. Entre com o usuário habitual e confira a identidade, os equipamentos e a última sessão conhecida. Em Ajuda → Sobre o ThermoPower, confira o identificador do build com build-info.json. Ao reabrir a aplicação, o navegador revalida o HTML e recebe as referências aos arquivos desta versão.
5. Para voltar à R7, encerre o Hotfix1 e abra o BAT na pasta R7 anterior, com a base compatível. Guarde a cópia anterior para recuperação. Não copie um banco em uso isoladamente de seus arquivos auxiliares.

## Atalho opcional

Na pasta extraída, clique com o botão direito em **Criar-Atalho-ThermoPower.ps1** e escolha **Executar com o PowerShell**. Também é possível abrir o PowerShell nessa pasta e executar `powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\Criar-Atalho-ThermoPower.ps1`. O atalho **ThermoPower Monitor** na área de trabalho do usuário inicia o BAT do pacote com seu diretório correto. Se faltar o volume, o Windows mostra um aviso. Ao mudar a letra do pendrive ou a pasta da aplicação, execute novamente o script a partir do novo local.

## Exportar um ensaio

Em Sessões, abra o ensaio, selecione os canais e a potência e aplique o período desejado. Abra **Exportar**, escolha o formato e confira o nome do arquivo. Ele começa com o título do ensaio e pode ser editado para esta exportação. A prévia mostra o nome normalizado e o destino.

- **Salvar no ThermoPower** está disponível para administradores e operadores. A aplicação grava no diretório de relatórios configurado, em subpastas por ano e mês da exportação. No pendrive, o caminho usual é `Dados-R7\reports\AAAA\MM`. O sistema confirma o caminho após a gravação. Se o nome já existir, acrescenta (2), (3) e assim por diante.
- **Baixar pelo navegador** usa as preferências de download do navegador. Copie ou compartilhe o arquivo conforme as permissões aplicáveis. Os formatos disponíveis incluem PDF, XLSX, CSV, PNG e JPEG.
- Em caso de falta de espaço ou permissão, corrija o destino e repita a exportação. O título e os dados do ensaio continuam no histórico.

## Verificação física do Hotfix1

1. Associe as portas já cadastradas. Confira 19200, 8-N-1 e o endereço configurado no WH. Antes do ensaio, com a porta livre, use o diagnóstico individual e registre tempos das 32 consultas, CRC, timeout e canais OPEN.
2. Conecte WH e GPM. Inicie um ensaio de homologação e anote horário, número, cadência observada por fonte, contagens, idade da última leitura e lacunas. Exercite uma e depois múltiplas abas. Compare monitor e histórico sobre o mesmo intervalo.
3. Exporte o diagnóstico com a aquisição ainda ativa, inclusive quando houver atraso. Confira consultas parciais, tempo de varredura, buffer, demora de commit e publicação, filas WebSocket e recuperação. O diagnóstico offline só dispõe das evidências persistidas.
4. Sob supervisão da bancada, confira pausa, retomada e recuperação de cada fonte. Finalize, reabra o histórico e compare contagens e canais com as exportações. Para uso prolongado, valide o conjunto com o pendrive real e registre variação de cadência ao longo de 20–24 h.
5. Em caso de nova lacuna, preserve logs, diagnóstico, horário e cópia consistente do banco. A sessão 88 requer seus registros originais para atribuir a origem dos atrasos. A meta térmica depende do instrumento e do armazenamento da bancada.

O pacote Windows não contém credenciais predefinidas do Render. Configurações anteriores podem ser reutilizadas pelo cofre do mesmo usuário Windows.
