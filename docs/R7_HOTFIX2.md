# ThermoPower Monitor 0.7.1 R7 Hotfix2

## Atualização no pendrive

Finalize o ensaio e feche o aplicativo. Preserve a pasta R7-Hotfix1 e os backups existentes. Extraia o ZIP em uma nova pasta, por exemplo `D:\Thermo Power\R7-Hotfix2`. Execute `Iniciar-ThermoPower-R7.bat` nessa pasta usando o mesmo usuário Windows. Confirme o caminho do banco existente `D:\Thermo Power\Dados-R7\data\thermopower.db` antes de iniciar. Confira um ensaio conhecido no histórico e a revisão em Diagnóstico. Para o atalho, utilize o script incluído com a nova instalação. O pacote Windows não contém credenciais predefinidas do Render. Configurações já presentes no cofre do mesmo usuário Windows podem ser reutilizadas.

## Operação

Em Equipamentos, um administrador pode selecionar 1, 2, 3 ou 5 segundos para cada GPM-8213 e WH-XL-32 desconectado. O ajuste vale na próxima conexão. Cadastros anteriores conservam o intervalo padrão de 1 s. Comece a homologação com 3 s nas duas fontes. O perfil nominal a avaliar em seguida é 1 s no GPM e 3 s no WH. Uma leitura térmica individual percorre os 32 canais antes de publicar o quadro. OPEN permanece sem temperatura.

As linhas conectam medições válidas da mesma sessão nos instantes registrados. Passe sobre um intervalo sem dados para consultar os horários e a fonte. A linha entre dois pontos não comprova aquisição contínua. Os detalhes técnicos registram a cobertura. O CSV e o XLSX preservam os campos ausentes. A energia mantém a integração trapezoidal entre amostras elétricas elegíveis da mesma época de aquisição, limitada pelo intervalo máximo configurado (padrão de 60 s). Uma queda de energia permite recuperar os lotes confirmados. Um lote ainda na memória pode se perder.

## Roteiro de homologação física

1. Com o produto desligado, ajuste as duas fontes para 3 s e conecte os instrumentos. Confirme a identificação, os canais esperados e leituras recentes na tela de tempo real.
2. Inicie o ensaio e confirme a temperatura inicial. Compare com os mostradores, incluindo 0 W se essa for a leitura física. Registre o instante em que ligar o produto.
3. Observe a potência durante a subida e o pico. Acompanhe o aquecimento e a estabilização por pelo menos 20 minutos. Registre amostras de referência e horários dos instrumentos.
4. Finalize e abra o histórico. Confira o pico, a temperatura máxima, o horário das primeiras leituras, a contagem persistida e o intervalo mediano e P95 por fonte. A 3 s, 20 minutos correspondem a aproximadamente 400 ciclos por fonte. Investigue varreduras térmicas saudáveis repetidamente acima de 5 s.
5. Gere PDF, PNG e CSV. Confira a continuidade interna, amostras originais e cobertura. Exporte o diagnóstico e compare as contagens, cadências, latências de commit e fila com a sessão 90.
6. Em ensaio separado e autorizado, interrompa uma fonte por vez. Verifique que a outra continua, a sessão é preservada e a reconexão volta a produzir medições novas. Passe sobre a linha após o retorno e confira os timestamps no CSV e os eventos no diagnóstico.
7. Registre o meio de armazenamento, a revisão, configuração, resultados e decisão de bancada. Avance para 20–24 horas físicas somente depois da aprovação desse ensaio inicial.
