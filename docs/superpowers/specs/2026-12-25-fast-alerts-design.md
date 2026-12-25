# Alertas rápidos no Android

**Objetivo:** remover o Telegram e avisar na app Android pouco depois de cada movimento.

**Restrições:** não encontrámos webhook na Pluxee. Desde 22/12/2026, a Cloudflare da Pluxee bloqueia o servidor (HTTP 403), por isso a verificação tem de partir do telemóvel.

**Abordagens**
- Servidor + push: rejeitada, porque o servidor está bloqueado.
- Serviço permanente na app: notificação fixa e mais bateria.
- **Alarmes exatos (escolhida):** o telemóvel acorda, verifica e volta a dormir.

**Decisões**
- A cada 2 minutos entre 11:30–15:00 e 18:30–22:30; no resto do dia, 15 minutos com WorkManager.
- Uma falha suspende as verificações rápidas até a verificação de 15 minutos voltar a funcionar.
- Se a Pluxee recusar o acesso, a app avisa uma vez.
