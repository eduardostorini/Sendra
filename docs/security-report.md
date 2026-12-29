# Relatório de segurança do Sendra

Escopo local de desenvolvimento em 29/12/2026. Não houve acesso SSH, implantação, alteração de CORS ou migração de produção. Nenhum teste invasivo foi realizado. As alterações prévias do WhatsApp permanecem no diretório de trabalho e não integram esta entrega.

O console Flask usa Jinja, Flask-WTF, SQLAlchemy, PostgreSQL, Redis, Celery, Gunicorn e Compose. Integrações incluem MapLeads, OpenWA e provedores de envio. O projeto já usava scrypt, HttpOnly, SameSite Lax, CSRF, filtros ORM de workspace, limites de corpo, normalização de e-mail e proteção parcial de CSV. A prioridade foi impedir acesso fora do vínculo da conta, revogar sessões e limitar autenticação antes de reforçar arquivos, observabilidade e empacotamento.

## Resultado

São 16 melhorias, contadas uma vez por linha numerada. Validação significa teste local do comportamento indicado. Nenhuma linha representa certificação de produção ou cobertura integral do ASVS.

| Categoria | Prioridade | Controle implementado | Arquivos alterados | Status |
|---|---|---|---|---|
| 01 Vínculo | CRÍTICA | Revalidação por requisição e troca autorizada | app/__init__.py, app/security.py | IMPLEMENTADO E VALIDADO |
| 02 Privacidade | ALTA | Lista de workspaces restrita para membros | app/__init__.py | IMPLEMENTADO E VALIDADO |
| 03 Administração | CRÍTICA | IDs explícitos nas configurações e entregabilidade | app/security.py, app/modules/deliverability/routes.py | IMPLEMENTADO E VALIDADO |
| 04 Sessões | CRÍTICA | Identificador aleatório, registro Redis e revogação individual ou coletiva | app/security.py, app/users.py | IMPLEMENTADO E VALIDADO |
| 05 Expiração | ALTA | Prazo absoluto e inatividade por TTL | app/security.py, app/config.py | PARCIALMENTE IMPLEMENTADO |
| 06 Reautenticação | ALTA | Login recente para POST administrativo em settings | app/security.py | IMPLEMENTADO E VALIDADO |
| 07 Cadastro | ALTA | Convite externo, senha mínima de 12 e resposta de duplicidade uniforme | app/users.py, app/templates/registration_fields.html | IMPLEMENTADO E VALIDADO |
| 08 Recuperação | ALTA | Código assistido de uso único com expiração e revogação | app/security.py, app/templates/register.html | IMPLEMENTADO E VALIDADO |
| 09 Abuso | ALTA | Contadores por IP, e-mail ou usuário e rota com 429 | app/security.py, app/config.py | IMPLEMENTADO E VALIDADO |
| 10 HTTP | ALTA | Cookie Secure em produção, HSTS, CSP parcial, restrições de iframe, permissões e referrer | app/security.py, app/__init__.py | PARCIALMENTE IMPLEMENTADO |
| 11 Importação | ALTA | MIME e rejeição de indícios de binário na importação de contatos | app/modules/contacts/routes.py | IMPLEMENTADO E VALIDADO |
| 12 Exportação | ALTA | Lista de formatos e neutralização adicional de fórmulas | app/modules/contacts/routes.py, app/modules/contacts/validators.py | IMPLEMENTADO E VALIDADO |
| 13 Auditoria | MÉDIA | Correlação, eventos HTTP estruturados, erro Redis genérico, ocultação de parâmetros SQL e rotação | app/security.py, app/config.py, compose.yaml | PARCIALMENTE IMPLEMENTADO |
| 14 Containers | ALTA | Capabilities removidas nos serviços Python, no-new-privileges, exclusões, código de propriedade root e uploads graváveis | Dockerfile, compose.yaml, .dockerignore, .gitignore, .env.example | IMPLEMENTADO, AGUARDANDO VALIDAÇÃO |
| 15 Filas | MÉDIA | Serialização JSON explícita e expiração de resultados | app/config.py | IMPLEMENTADO, AGUARDANDO VALIDAÇÃO |
| 16 Dependências | ALTA | Atualizações, inventário CycloneDX e CI | requirements.txt, requirements-test.txt, docs/sbom.cdx.json, .github/workflows/security.yml | PARCIALMENTE IMPLEMENTADO |
| MFA | ALTA | Segundo fator e recuperação de fatores | — | PENDENTE |
| Infraestrutura | CRÍTICA | Papéis SQL, ACL Redis, backup e restauração, proxy e TLS | — | PENDENTE |

## Evidência e limites

* Python 3.10 no Windows, ambiente virtual com acesso a pacotes instalados, SQLite em memória, FakeRedis e dados fictícios. A execução final de python -m pytest tests -q aprovou 231 casos, zero falhas, dois avisos de depreciação Celery. Inclui 20 casos novos em tests/test_security.py. A perda do registro simulou o vencimento por ociosidade. Não houve espera do TTL em Redis real. Os testes do motor externo mapleads/upstream não fazem parte da suíte tests.
* Em tests/test_app.py o convite passou a ser fictício e o cadastro repetido espera resposta genérica. O teste de contato manual acompanha a migração 0032. Em tests/test_points.py a comparação distingue Email de Email status. As duas últimas falhas foram reproduzidas em cópia separada do HEAD antes do ajuste. A simulação de sessão sem login continua limitada aos testes com LOGIN_DISABLED.
* docker compose --env-file .env.example --profile dev config -q e git diff --check retornaram zero. O daemon Docker estava indisponível. Não foram verificados build, volumes, serviços reais, navegação visual, envio externo ou PostgreSQL. Trivy e Gitleaks estão previstos no CI e não foram executados localmente.
* Flask 3.1.3, python-dotenv 1.2.2 e pytest 9.0.3 substituem 3.1.0, 1.0.1 e 8.3.4. FakeRedis 2.28.1 só para testes. O pip-audit após as alterações identificou 49 alertas em 74 componentes resolvidos localmente, sendo 2 em dnspython 2.8.0, 4 em Tornado 6.5.10 e 43 em Pillow 12.3.0. O inventário não equivale à imagem Python 3.12. Repetir nela e atualizar com teste de compatibilidade. O CI pode falhar enquanto persistirem alertas.
* Documentação adicional em SECURITY.md, docs/security-configuration.md, docs/security-checklist.md e docs/incident-response.md.

## Antes de liberar

Não há nova migração. Configure SENDRA_ENV, SENDRA_ADMIN_IDS e REGISTRATION_CODE_HASH conforme a política de cadastro. Ajustes opcionais incluem AUTH_LIMIT, TRANSFER_LIMIT, SESSION_IDLE e SESSION_ABSOLUTE. Confirme SECRET_KEY, POSTGRES_PASSWORD e o acesso ao Redis. Sessões antigas exigirão login. O redirecionamento para login após 15 minutos pode descartar campos de um POST administrativo. Membros não administradores recebem 403 em configurações globais. Confira navegação e permissões com contas de homologação.

Siga os [comandos de implantação](security-configuration.md) em ambiente isolado. Para rollback, preserve primeiro logs, banco e volumes, restaure a imagem, o Compose e a configuração da versão anterior e execute docker compose up -d --no-build com as imagens anteriores disponíveis. Verifique saúde e autenticação. Não restaure cookies antigos. Rotacione a chave de assinatura após avaliar usos adicionais. A versão anterior não consulta a revogação Redis, portanto mantenha acesso restrito durante a reversão.

Ainda é necessário revisar consultas diretas, modelos sem workspace, tarefas assíncronas, caches e isolamento de integrações. Avaliar RLS com papel sem BYPASSRLS e contexto por transação antes de aplicar políticas. Separar usuário de aplicação e migração. Restringir porta 17483 ao proxy confiável, aplicar TLS, limites de recursos, ACL e política de memória Redis sem remoção de sessões ou filas. Testar backups criptografados e restauração. Revisar segurança de redirecionamentos e saída de rede, assinaturas e repetição de webhooks, escopos de APIs, anexos fora da importação de contatos e antivírus. CSP ainda não limita scripts. Revisar registros de exceções e eventos de negócio, retenção, privacidade e política de exclusão com os responsáveis. A avaliação não certifica conformidade LGPD.
