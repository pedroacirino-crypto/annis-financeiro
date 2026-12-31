-- Aviso "Envio a partir de 12/01" (Pedro, 30/12/2026): sai das descrições às
-- 6h de 12/01 (09h UTC). O job se desagenda depois de disparar.
select cron.schedule('annis-envio-1201', '0 9 12 1 *',
  $$select avisos.disparar_workflow('envio-1201.yml', '{"acao": "retirar"}');
    select cron.unschedule('annis-envio-1201')$$);
