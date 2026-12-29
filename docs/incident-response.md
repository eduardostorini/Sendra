# Resposta a incidentes

1. Registre horário UTC, escopo, IDs de requisição e responsável. Restrinja o acesso afetado. Preserve logs e snapshots em armazenamento privado com controle de acesso e registro de custódia. Evite copiar informações pessoais para tickets.
2. Execute `docker compose exec web flask --app wsgi:app revoke-sessions ID` para cada conta afetada. Isso invalida também os códigos anteriores. Em caso de exposição geral, rotacione SECRET_KEY em todas as réplicas e reavalie tokens assinados e dados criptografados antes da troca.
3. Troque credenciais SSH expostas por chave verificada em uma segunda conexão. Revogue as antigas. Rotacione segredos de banco, Redis, SMTP, APIs e convites no provedor e nos consumidores. Reinicie serviços e confira revogação. Não apague filas nem restaure sessões antigas do Redis.
4. Restaure o backup criptografado em rede isolada sem envios externos. Valide integridade, contagens por workspace e permissões. Reconcilie eventos e filas antes de liberar tráfego. Aprove a recuperação com o responsável e registre perdas e tempos.
5. Acione o encarregado de privacidade para avaliar impacto e notificações. Documente causa, correção e testes de regressão.
