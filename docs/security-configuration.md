# Configuração segura

Use Python 3.12 e Redis 7.4. Instale requirements-test.txt para testes. O modo de testes usa SQLite, Celery em memória e FakeRedis. Ative LOGIN_DISABLED somente nas simulações que dispensam autenticação. Use dados fictícios e diretório temporário para uploads.

## Ambiente

* Defina SENDRA_ENV=production explicitamente. O padrão do Compose é development. Configure SECRET_KEY com pelo menos 32 bytes aleatórios, POSTGRES_PASSWORD forte e compatível com URL, DATABASE_URL PostgreSQL e REDIS_URL privado. O Compose constrói as duas URLs. Nunca use os valores de exemplo em produção.
* SENDRA_ADMIN_IDS recebe IDs numéricos separados por vírgulas sem espaços. Confira os IDs fora da aplicação, inclusive os antigos DELIVERY_ADMINS. Reinicie todas as réplicas após a alteração. A administração de configurações exige login nos últimos 15 minutos para gravações. A troca de workspace exige associação, inclusive para administradores.
* REGISTRATION_CODE_HASH vazio desabilita novos cadastros públicos. Para ativar, gere o hash scrypt de um convite aleatório usando werkzeug.security.generate_password_hash com entrada oculta via getpass. Guarde o hash entre aspas simples no arquivo de ambiente para preservar os cifrões. O cadastro concede acesso ao workspace default. Restrinja a distribuição e rotacione após uso.
* SESSION_IDLE=1800 e SESSION_ABSOLUTE=43200 em segundos. Logout remove a sessão do Redis. A ausência do registro impede acesso. Em produção o cookie exige HTTPS e o token CSRF dura uma hora. Mantenha host e esquema HTTPS corretos no proxy. Não confie em headers de origem não autenticada.
* AUTH_LIMIT=12 por e-mail em cinco minutos, cinco vezes esse valor por IP e rota. Recuperação usa o limite por IP. TRANSFER_LIMIT=120 por usuário e endpoint de transferência em cinco minutos. Verifique o IP visto pelo servidor antes de ativar atrás de proxy. MAX_UPLOAD_MB=100 limita a requisição. Ajuste o limite no proxy.
* Exceções de CSRF existentes incluem coleta de sites, formulários externos, pontos e eventos de campanhas. Verifique tokens e assinaturas de cada integração. Nunca estenda a exceção a rotas de sessão.

## Operação

Em homologação com configuração própria, execute `docker compose config -q`, `docker compose build`, `docker compose up -d postgres redis`, `docker compose up -d web` e, após health positivo, `docker compose up -d`. O entrypoint executa as migrações existentes. Não há nova revisão. Verifique /health e teste login, troca de workspace, importação, exportação, filas e logout.

Para recuperação assistida, confirme a identidade fora do sistema. Execute `docker compose exec web flask --app wsgi:app issue-reset ID` em terminal privado. Entregue o código pelo canal verificado, nunca em URL ou ticket. Use /reset-password em até 15 minutos. O uso bem-sucedido revoga as sessões e os outros códigos da conta. A emissão imprime o código no terminal. Evite gravação da sessão.

Limite o acesso aos logs. O Compose mantém cinco arquivos de 10 MB por serviço Python. Defina retenção e exclusão também na coleta externa, nos backups e nas exportações. Documente finalidade, responsáveis e atendimento de solicitações LGPD. Estas medidas não atestam conformidade legal.
