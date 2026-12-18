# ThermoPower Monitor 0.7.1 Engineering Integrated R7 Hotfix6

## Atualizar a instalação portátil

1. Finalize o ensaio e feche o ThermoPower Monitor.
2. Extraia o ZIP completo em uma pasta nova `R7-Hotfix6`, ao lado das pastas `Dados-R7` e `R7-Hotfix5`. Mantenha o executável, a pasta `_internal` e os demais arquivos juntos.
3. Execute `Iniciar-ThermoPower-R7.bat` na pasta nova. Confira em Sessões se os ensaios anteriores aparecem. Se o inicializador indicar que a base está ausente, confira a localização de Dados-R7. A opção /novo é exclusiva para instalações novas.
4. Para atualizar o atalho, execute `Criar-Atalho-ThermoPower.ps1`. Para voltar ao Hotfix5, feche o aplicativo e execute o BAT da pasta anterior.

A versão mantém o esquema de dados do Hotfix5. A atualização compatível reutiliza o banco existente. Mantenha a rotina normal de cópias de segurança do laboratório.

## Gerar um HTML interativo

1. Em **Sessões**, abra um ensaio. Confira o período analisado. Se alterar os horários, aplique o período antes de exportar.
2. Escolha **Exportar → HTML interativo · offline**. Use um nome apropriado para o destinatário. Esse texto também aparece no título do relatório.
3. Revise os nomes dos canais e as séries marcadas. A potência inclui os indicadores elétricos de potência e energia. Empresa, unidade e logotipo exigem seleção adicional. Dados do operador, anotações, alertas internos e configurações dos equipamentos ficam de fora. Séries sem leitura válida são omitidas.
4. Escolha **Salvar no ThermoPower** ou **Baixar pelo navegador** conforme o perfil. Envie somente o arquivo .html a pessoas autorizadas.
5. Abra a cópia em um navegador atualizado. Toque em uma curva para consultar o ponto representado mais próximo. Use +, − ou dois dedos para ampliar, arraste a janela ampliada e escolha **Restaurar** para voltar ao período inteiro. Selecione os canais na legenda para ocultar ou exibir curvas. Em telas pequenas, os códigos correspondem aos nomes da tabela.

Os indicadores e a tabela consideram todas as leituras válidas do recorte. O zoom altera apenas a visualização. O gráfico usa até 2.048 pontos reais por série, incluindo extremos. As linhas entre leituras são guias visuais. Para verificar todas as amostras, use XLSX ou CSV. O PDF técnico e o resumo executivo continuam disponíveis.

A cópia funciona sem internet ou instalação do ThermoPower. Alguns visualizadores de anexos e gerenciadores de arquivos bloqueiam JavaScript, especialmente em celulares. Salve o arquivo e abra-o em um navegador que permita HTML local. Os indicadores e a tabela são estáticos e podem ser consultados mesmo sem executar o gráfico.

## Escolher entre arquivo e link

- **HTML offline** contém os dados selecionados em texto legível. Qualquer pessoa com o arquivo pode ler, copiar ou alterar o conteúdo. Não há senha, expiração, revogação ou atualização automática. Ocultar uma curva na cópia não remove os dados. Exclua as séries confidenciais antes de gerar o HTML.
- **Link local** depende da instalação em execução e de acesso ao endereço dessa instalação.
- **Portal externo** é opcional. Exige servidor configurado, por exemplo no Render, e internet. Publica uma cópia do resultado da sessão finalizada no período oficial salvo. Permite controlar senha, validade, revogação e permissões de consulta e download. A revogação não recolhe cópias já baixadas.

O pacote Windows não inclui credenciais predefinidas do Render. Configurações anteriores podem ser reutilizadas quando presentes no cofre do mesmo usuário Windows.

Esta candidata desktop mantém a aquisição do Hotfix5. A homologação física no laboratório e a verificação nos celulares de destino permanecem pendentes.
