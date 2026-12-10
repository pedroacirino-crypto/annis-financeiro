-- Aviso "Envio a partir de 16/12" (Pedro, 10/12/2026): sai das descrições às
-- 6h de 16/12 (09h UTC). O job se desagenda depois de disparar.
select cron.schedule('annis-envio-1612', '0 9 16 12 *',
  $$select avisos.disparar_workflow('envio-1612.yml', '{"acao": "retirar"}');
    select cron.unschedule('annis-envio-1612')$$);
