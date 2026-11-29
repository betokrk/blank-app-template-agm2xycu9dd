-- Recalcula os pontos das provas de credenciadora pela Tabela 4 do Art. 14
-- (revisão de 29/11/2026). Migração de dados: roda uma vez.
--
-- Regras (regulamento 2027, Art. 14):
--   * os 50% melhores recebem 12 (divisão quebrada arredonda para cima:
--     5 participantes -> 3 recebem 12);
--   * 1º, 2º e 3º após os 50% recebem 10, 8 e 6; os demais concluintes, 4;
--   * não concluinte recebe 2;
--   * categoria com 1 ou 2 participantes: TODOS recebem 12 (inciso II);
--   * prova da Região 8: todo concluinte recebe 12 (inciso III);
--   * o número de participantes é o de conjuntos COM média (Art. 14, § 3º).
-- Resultado oficial publicado pela ABCCC (selo = 'oficial') não é tocado.

with part as (
  select i.evento_id, i.categoria_id, count(*) as n
    from inscricao i
   where exists (select 1 from nota n where n.inscricao_id = i.id)
   group by i.evento_id, i.categoria_id
)
update resultado r
   set pontos = case
         when r.selo = 'oficial' then r.pontos
         when coalesce(i.concluiu, true) = false then 2
         when p.n is null then r.pontos
         when p.n <= 2 then 12
         when r.posicao is null then r.pontos
         when r.posicao <= ceil(p.n::numeric / 2) then 12
         when r.posicao - ceil(p.n::numeric / 2) = 1 then 10
         when r.posicao - ceil(p.n::numeric / 2) = 2 then 8
         when r.posicao - ceil(p.n::numeric / 2) = 3 then 6
         else 4
       end
  from inscricao i
  left join part p
         on p.evento_id = i.evento_id and p.categoria_id = i.categoria_id
 where r.inscricao_id = i.id
   and r.origem is distinct from 'final'
   and r.selo is distinct from 'oficial';
