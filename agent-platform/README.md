# Agent Platform — plateforme multi-agents semi-autonome (8 agents)

Implémentation de `docs/architecture.md` v0.2. Les agents collaborent seuls à l'intérieur de la plateforme ;
**toute action externe exige l'approbation explicite du propriétaire** (portes G1–G4, GX).

| Code | Agent | Fait | Ne peut pas |
|---|---|---|---|
| M1 | Manager / Orchestrateur | plan, répartition, approbations, rapport final | agir à l'extérieur |
| A2 | Research | lecture web limitée aux domaines approuvés (G1), sources citées | écrire à l'extérieur |
| A3 | Analysis | calculs en bac à sable **sans réseau** | accéder au web |
| A4 | Writing | rapports, brouillons d'e-mails | envoyer |
| A5 | Validation | contrôle indépendant (citations, chiffres recalculés, secrets, injections) | modifier les livrables |
| A6 | Content Creator | posts, plans de présentation | publier |
| A7 | Execution | **seul** à exécuter une action externe, avec jeton à usage unique lié à l'empreinte approuvée | agir sans G3/G4 |
| A8 | Cybersecurity & Defense | surveillance, quarantaine, gel, suspension, kill switch | toute action offensive (R5) |

## Démarrage local

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e . pytest
export AP_OWNER_TOKEN='<long jeton secret>' AP_PLATFORM_SECRET='<autre secret>'
AP_EMBEDDED_WORKER=1 agentplatform serve   # API + interface + agents en continu : http://127.0.0.1:8000
```

Sans `AP_EMBEDDED_WORKER=1`, lancer `agentplatform worker` dans un 2e terminal (mode Docker Compose).

Utilisation : se connecter avec `AP_OWNER_TOKEN`, remplir « Nouvelle mission », puis valider les demandes
qui apparaissent dans « À valider » (plan G1, livrables G2, actions externes G3). Les livrables s'affichent
directement sur la page de la mission.

Avec Docker (PostgreSQL 16) : définir `AP_DB_PASSWORD`, `AP_OWNER_TOKEN`, `AP_PLATFORM_SECRET`, puis `docker compose up --build`.

## Cycle d'une mission

1. `POST /api/v1/missions` → M1 produit le plan → **G1** (plan + domaines web autorisés).
2. A2 → A3 → A4/A6 → A5 (transmissions contrôlées par la matrice de flux).
3. Verdict A5 : `changes_requested` → reprise automatique (2 cycles max), sinon escalade ; `approved` → **G2**.
4. Actions externes proposées par M1 → **G3** une par une ; R4 (public/irréversible) → double confirmation.
5. A7 exécute, M1 rédige le rapport final.

Exemple de `spec` :

```json
{"deliverables": ["report", "email", "content"],
 "questions": ["Comment évoluent les ventes en ligne ?"],
 "sources": {"urls": ["https://exemple.fr/etude"], "domains": ["insee.fr"]},
 "documents": [{"title": "Note interne", "text": "..."}],
 "data": {"ventes": [100, 120, 135, 160]},
 "email": {"to": "direction@exemple.fr"},
 "validation": {"required_sections": ["Conclusion"], "max_post_chars": 1300},
 "external_actions": [{"integration": "local_outbox", "action": "deliver", "content_from": "email"}]}
```

## Configuration (`AP_*`)

| Variable | Défaut | Rôle |
|---|---|---|
| `AP_DATABASE_URL` | SQLite local | `postgresql+psycopg://…` en production |
| `AP_OWNER_TOKEN` | — | authentification propriétaire (API, interface) |
| `AP_PLATFORM_SECRET` | — | clé HMAC des jetons d'exécution |
| `AP_LLM_PROVIDER` | `offline` | `offline`, `openai` (compatible), `anthropic` |
| `AP_LLM_API_KEY` / `AP_LLM_MODEL` / `AP_LLM_BASE_URL` | — | fournisseur LLM |
| `AP_EMBEDDED_WORKER` | `0` | `1` : les agents tournent dans le processus du serveur |
| `AP_SEARCH_BACKEND` | `wikipedia` | `wikipedia` (sans clé) ou `brave` (tout le web) |
| `AP_SEARCH_API_KEY` | — | clé Brave Search API |
| `AP_SEARCH_LANG` | `fr` | langue Wikipédia |

### Recherche web ouverte

`"web_search": true` dans la `spec` (case « Recherche web ouverte » dans l'interface) : A2 cherche chaque question
puis lit les meilleurs résultats. Le périmètre G1 devient « tout le web public, lecture seule » et reste soumis
à ton approbation, au budget de requêtes, au blocage des adresses internes et à l'analyse d'injection par A8.

Sans clé LLM, les agents fonctionnent en mode **déterministe** (extraction, calculs, gabarits).

## Planification adaptative (M1)

M1 construit le plan à partir des besoins détectés dans le brief, la `spec` et **chaque retour de refus** :
recherche web, recherche scientifique (Crossref, références avec DOI), conception (A4), implémentation (A7,
`implement` : dossier d'exigences + code fourni exécuté en bac à sable sans réseau), évaluation (A3), points de
contrôle humains (M1 `checkpoint`), sections obligatoires et critères A5 mesurables.

- Refus G1 : le commentaire est conservé dans `spec._feedback_history` ; le plan révisé contient `revision.changes`
  (différences structurelles) et `revision.unmet` (demandes impossibles et pourquoi).
- Un plan identique au plan refusé n'est jamais resoumis : M1 pose une question au propriétaire.
- `POST /api/v1/missions/{id}/replan` (bouton « Demander un nouveau plan à M1 ») : arrête le travail en attente et relance M1 avec ton retour ; nouvelle G1 obligatoire.
- `plan_hash` ne porte que sur la structure du plan.
- `spec.implementation = {"code": "...", "tests": "def test_...(): ..."}` : A7 exécute ces tests ; sans code, aucun
  résultat n'est revendiqué. `spec.data` : mesures réelles analysées par A3.

## Intégrations

`local_outbox` (active, écrit dans `var/outbox/`), `email_smtp` et `webhook` (désactivées).
Nouvelle intégration : `POST /api/v1/integrations` puis `POST /api/v1/integrations/{code}/enable` → revue A8 automatique + approbation **GX**.

## Tests

```bash
pytest                                                     # SQLite
TEST_DATABASE_URL=postgresql+psycopg://… pytest            # PostgreSQL
```

## Limites connues

- Les fournisseurs LLM `openai`/`anthropic` et les connecteurs SMTP/webhook sont écrits mais **non testés contre des services réels**.
- Recherche sans clé limitée à Wikipédia ; pour tout le web, configurer Brave Search (`AP_SEARCH_BACKEND=brave`).
- Bac à sable : `unshare -rn` (Linux, espaces de noms utilisateur requis) ; refusé sinon.
- Schéma créé par `create_all` (pas encore de migrations Alembic).
