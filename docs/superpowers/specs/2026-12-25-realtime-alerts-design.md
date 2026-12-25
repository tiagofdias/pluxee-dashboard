# Alertas em tempo real no Android

**Objetivo:** remover o Telegram e avisar na app Android cerca de 1 minuto após cada movimento.

**Restrição:** não encontrámos webhook na Pluxee, por isso é preciso consultá-la periodicamente.

**Abordagens**
- **Servidor + FCM (escolhida):** pouca bateria e funciona com a app fechada. Exige Firebase e a sessão na memória do servidor.
- Serviço permanente na app: sem servidor, mas com mais bateria e uma notificação fixa.

**Decisões**
- O push só acorda a app; os dados vêm da Pluxee e a deduplicação existente mantém-se.
- Só a conta de `PLUXEE_BENEFIT_ID` se pode registar, com a sessão validada na Pluxee.
- A sessão nunca é gravada em disco. Um push para um tópico pede novo registo após reinício.
- A verificação de 15 minutos fica como reserva.
