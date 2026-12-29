# Antes de cada deploy

- [ ] Confirmar ambiente, IDs administrativos, convite, origem dos segredos e rotação.
- [ ] Revisar alterações de CORS, permissões, consultas e filas por workspace.
- [ ] Executar pytest, pip-audit, Gitleaks e Trivy. Analisar alertas e SBOM da imagem alvo.
- [ ] Validar Compose e imagem com volumes novos e existentes. Verificar permissões de uploads e agenda do beat.
- [ ] Confirmar TLS, renovação, host, IP de origem, limites e portas privadas. Restringir acesso direto à porta web.
- [ ] Verificar backups criptografados e restaurar uma cópia isolada antes da entrega.
- [ ] Validar CSRF, login, expiração, logout, recuperação, acesso negado entre tenants e saúde das filas.
- [ ] Revisar logs, alertas, retenção, plano de reversão e responsável pelo plantão.
