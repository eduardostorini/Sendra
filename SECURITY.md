# Segurança do Sendra

Relate incidentes em canal privado ao responsável técnico da instalação ou pela opção de relato privado do repositório, se habilitada. Inclua versão, horário UTC, impacto e identificador da requisição. Remova dados pessoais e credenciais. Não publique detalhes antes da correção.

Desenvolva em instâncias isoladas. Exija autorização no servidor, valide o vínculo ao workspace antes de consultar dados, aplique o filtro também em SQL direto e em tarefas, mantenha CSRF nos formulários e use escape contextual. Use variáveis do ambiente para segredos e revise logs e dependências em cada entrega. Consulte [configuração](docs/security-configuration.md) e [resposta a incidentes](docs/incident-response.md).
