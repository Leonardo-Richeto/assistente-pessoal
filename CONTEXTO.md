# Contexto do projeto

Desde 2026-10-24, o estado, o histórico, as decisões e o prompt da próxima etapa moram no vault do Leonardo,
não neste repo, que é público (D22 de `decisoes-do-assistente-pessoal`). Leia, em `10-projetos/assistente-pessoal/`:

1. `_assistente-pessoal.md`: objetivo e "Estado em AAAA-MM-DD".
2. `proxima-etapa-do-assistente-pessoal.md`: o prompt da próxima sessão, as pendências e como passar a etapa.
3. `decisoes-do-assistente-pessoal.md` e `registro-do-assistente-pessoal.md`, só o que precisar.

Onde está o vault: só no i7 (`/srv/assistente/vault`). De qualquer outra máquina ou da nuvem, leia e grave só pelo
conector Assistente (`buscar_vault`, `ler_nota`, `vault_patch_note`, `escrever_nota`); a pasta local do Mac ou do PC é
cópia velha e vai sair (D29, 2026-11-26). O conteúdo antigo deste arquivo continua no git (`git show 7150b70:CONTEXTO.md`).
