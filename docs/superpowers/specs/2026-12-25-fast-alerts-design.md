# Alertas rápidos no Android

**Objetivo:** remover o Telegram e avisar qualquer utilizador da app Android pouco depois de a empresa carregar o cartão. As compras são secundárias.

**Restrições:** não encontrámos webhook na Pluxee. Desde 22/12/2026, a Cloudflare da Pluxee bloqueia o servidor (HTTP 403), por isso a verificação tem de partir do telemóvel.

**Abordagens**
- Servidor + push: rejeitada, porque o servidor está bloqueado.
- Serviço permanente na app: notificação fixa e mais bateria.
- **Alarmes (escolhida):** o telemóvel acorda, verifica e volta a dormir.

**Decisões**
- A cada 15 minutos; a cada 5 minutos a menos de 3 dias do dia habitual, aprendido no telemóvel, até o carregamento chegar.
- Sem permissões especiais. Avisos de compras opcionais e desligados por omissão.
- Uma falha suspende as verificações rápidas até a verificação de 15 minutos voltar a funcionar.
- Se a Pluxee recusar o acesso, a app avisa uma vez.
