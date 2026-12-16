# ThermoPower Monitor 0.7.1 R7 Hotfix5

## Atualizar a instalação portátil

1. Finalize qualquer ensaio ativo e feche o ThermoPower.
2. Extraia o ZIP completo em uma pasta nova chamada R7-Hotfix5, ao lado da pasta Dados-R7.
3. Abra Iniciar-ThermoPower-R7.bat dentro da nova pasta. Confira um ensaio anterior em Sessões.
4. Para atualizar o atalho ThermoPower, execute Criar-Atalho-ThermoPower.ps1 na nova pasta.

O Hotfix5 utiliza o mesmo esquema SQLite do Hotfix4 e reutiliza a base existente. Para voltar à versão anterior, feche a aplicação e abra o BAT da pasta R7-Hotfix4 junto à mesma Dados-R7.

## Abrir e exportar um ensaio

Em Sessões, abra o ensaio para consultar os indicadores e as curvas. Em curvas densas, a linha e o tooltip permitem consultar as leituras sem desenhar um círculo para cada valor. Para examinar um trecho, use Selecionar no gráfico e Aplicar período. O botão Exportar utiliza as leituras originais do período e dos canais escolhidos.

O pacote não inclui credenciais predefinidas do Render. O cofre do mesmo usuário Windows pode fornecer configurações já gravadas.
