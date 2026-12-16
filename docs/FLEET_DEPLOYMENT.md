# Implantação e recuperação do piloto

## VM de homologação

A referência inicial é Ubuntu Server 24.04 LTS com 4 vCPUs, 8 GB RAM e SSD de 100 GB expansível. Instale Docker Engine e o plugin Compose pela administração da VM. Use uma rede privada ou VPN autorizada. Restrinja a porta 443 aos laboratórios e ao suporte autorizado. Não publique 5432 ou 8000. A instalação em produção depende da infraestrutura corporativa e de autorização.

Use a raiz da branch distribuída, com arquivos de shell em LF. A imagem backend contém as migrations do desktop e do servidor. A imagem do proxy compila a interface separada e usa Caddy. Não exponha as rotas do desktop nessa instalação. A aplicação requer PostgreSQL 16 e as migrações são aplicadas antes de abrir a API.

Crie .env fora do versionamento, com acesso exclusivo ao operador da VM, ou injete os valores pelo cofre da infraestrutura. Não imprima a configuração expandida. Gere segredos independentes com 32 bytes aleatórios em hexadecimal. O usuário da aplicação não deve ser superusuário.

| Variável | Uso |
|---|---|
| POSTGRES_PASSWORD | Administração interna do PostgreSQL. |
| FLEET_DB_PASSWORD | Usuário fleet da aplicação. Use hexadecimal para ser seguro na URL. |
| THERMOPOWER_JWT_SECRET | Assinatura de sessões. |
| FLEET_ADMIN_EMAIL | E-mail válido de acesso inicial. |
| FLEET_ADMIN_PASSWORD | Senha inicial forte de 12 a 72 bytes, necessária apenas com banco vazio. |
| FLEET_HOST | Nome DNS aprovado, sem caminho. Para o teste local use localhost. |
| FLEET_BIND | IP da interface autorizada. O padrão é 127.0.0.1. |

Para DNS público elegível, confirme a validação TLS pelo Caddy com a TI. Para rede interna use uma CA aprovada, por exemplo configurando a diretiva tls com certificado e chave montados como segredos em modo leitura no proxy. Distribua apenas a CA aos computadores confiáveis. Não publique a VM para contornar problemas de certificado.

```sh
docker compose -f docker-compose.fleet.yml config --quiet
docker compose -f docker-compose.fleet.yml up -d --build
docker compose -f docker-compose.fleet.yml ps
```

Confira /health pela origem HTTPS, faça login, remova a senha de bootstrap do ambiente e recrie o backend. Configure um laboratório de teste e siga AGENT_WINDOWS.md. Acompanhe atraso de sincronização, tamanho da fila, CPU, memória, latência de exportação e disco em condições de carga. Não avance para sete laboratórios antes de aprovar o piloto.

## Importar o histórico 0015

Use apenas cópia autorizada, fechada e consistente. Os testes exigem dados sintéticos. A ferramenta recusa sidecars, versão divergente, falta de tabelas, falhas de integridade, conflitos de laboratório ou identificadores. O modo padrão executa a importação em transação e faz rollback. Há uma origem imutável por laboratório. Identificadores iguais em laboratórios distintos ficam em esquemas PostgreSQL separados. As contas históricas preservam funções e hashes dentro do arquivo. O acesso ao servidor é provisionado explicitamente, sem ativar senhas, links ou comandos legados.

A partir da raiz da instalação, substitua o identificador 1 e o diretório pela cópia isolada, montada somente para leitura. Restrinja também o acesso aos relatórios de validação.

```sh
docker compose -f docker-compose.fleet.yml run --rm -T -v /srv/piloto:/import:ro backend python -m app.fleet.archive /import/copia.db --lab 1 > validacao.json
```

Confira status validated, SHA-256, todas as contagens e duplicate_sequences. A aplicação bloqueia sequências repetidas até revisão. Faça backup antes da aplicação. Repita o comando com --apply antes do redirecionamento, usando outro relatório. A repetição com a mesma origem confirma already_imported e verifica as contagens. A importação é integral por transação. Uma falha a reverte. Para desfazer depois do commit, suspenda o acesso e restaure o backup em banco separado, reconciliando quaisquer gravações posteriores antes da troca. Não sobrescreva o banco ativo. Arquivos binários externos referenciados por relatórios precisam ser preservados separadamente. O painel permite gerar PDF e XLSX das sessões arquivadas. Ensaios arquivados não são retomados remotamente.

## Backup, atualização e recuperação

Execute diariamente e antes de cada alteração, por agendador da VM, a partir da raiz da instalação. Use um volume separado, criptografado, montado no mesmo caminho para backup e conferência. Monitore falhas e espaço livre. Conserve cópias externas segundo a política de retenção da TI. Os dumps contêm dados sensíveis. Preserve o cofre, certificados, variáveis e referências externas separadamente.

```sh
sh scripts/fleet-backup.sh /mnt/backup
sh scripts/fleet-restore.sh /mnt/backup/NOME_DO_ARQUIVO.dump
```

O segundo comando cria outro banco e restaura dentro de uma transação. Compare versão, contagens, recibos, relacionamentos, autenticação e relatórios. Não troque a base enquanto houver divergências. Um backup antigo pode não conter amostras já confirmadas e retiradas da fila. Para recuperação com menor perda, a TI deve configurar também arquivamento de WAL e restauração pontual. Bloqueie a reconexão dos agentes durante a conferência de um banco restaurado.

Para atualizar, confirme o encerramento das aquisições e das filas, faça backup testado, registre os identificadores das imagens, troque para a revisão aprovada e execute novamente config, up e ps. Nunca use down com remoção de volumes. Retorne às imagens anteriores apenas se o esquema for compatível. Faça a primeira restauração em ambiente isolado. Não use o banco recuperado da Britânia antes da homologação e autorização.
