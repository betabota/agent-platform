# Architecture de la plateforme multi-agents autonome

> **Statut : PROPOSITION v0.2 — en attente de validation écrite.**
> Ce document décrit uniquement l'architecture. Aucun code n'est écrit. L'implémentation ne commencera qu'après validation écrite de ce document (porte **G0**, §10).

| Champ | Valeur |
|---|---|
| Version | 0.2 (remplace la v0.1, qui visait YA Coach) |
| Projet | Plateforme multi-agents **indépendante**, généraliste, pour des missions professionnelles |
| Agents | 8 : Manager/Orchestrateur, Research, Analysis, Writing, Validation, Content Creator, Execution, Cybersecurity & Defense |
| Mode | Semi-autonome : les agents travaillent et collaborent seuls en interne ; **toute action externe exige l'approbation explicite** du propriétaire |
| Décideur | Propriétaire de la plateforme (rôle `owner`) |
| Langue | Français |

### Sommaire

1. Objectif et principes
2. Vue d'ensemble (composants)
3. Spécification des agents
4. Interactions entre agents
5. Permissions et niveaux de risque
6. Flux de travail
7. Messages entre agents
8. Base de données
9. API
10. Portes d'approbation humaine
11. Règles de sécurité
12. Gestion des erreurs et relances
13. Évolutivité : ajouter des agents et des intégrations
14. Points ouverts

---

## 1. Objectif et principes

La plateforme reçoit une **mission** du propriétaire. Exemples : étude de marché, rapport d'analyse, dossier de veille, campagne de contenus, préparation d'un e-mail ou d'une publication. Elle la découpe en tâches, les fait réaliser par des agents spécialisés, contrôle la qualité et ne produit d'effet à l'extérieur qu'après approbation.

| # | Principe | Conséquence concrète |
|---|---|---|
| P1 | **Semi-autonomie** | Le travail interne (recherche autorisée, analyse, rédaction, validation) s'enchaîne sans intervention ; chaque action externe attend une approbation explicite |
| P2 | **Un seul point de sortie** | Seul l'agent **Execution** peut agir à l'extérieur, et uniquement avec un jeton d'approbation valide pour cette action précise |
| P3 | **Moindre privilège, refus par défaut** | Un agent n'a que les permissions listées dans sa politique (§5) ; tout le reste est refusé |
| P4 | **Séparation des pouvoirs** | Aucun agent ne valide son propre travail ; Validation ne produit pas, Execution ne décide pas, Manager n'exécute pas |
| P5 | **Traçabilité totale** | Chaque message, exécution, artefact, décision et alerte est écrit dans un journal d'audit en ajout seul (append-only), chaîné par hachage |
| P6 | **Honnêteté des résultats** | Aucun résultat présenté comme vérifié sans preuve (source citée, exécution enregistrée) ; les incertitudes sont signalées |
| P7 | **Défense uniquement** | L'agent Cybersecurity & Defense surveille, détecte et contient ; il n'effectue aucune action offensive |
| P8 | **Évolutivité** | Agents et intégrations sont déclarés dans un registre ; en ajouter un ne modifie pas le cœur (§13) |
| P9 | **Indépendance** | Aucun lien avec un projet particulier ; le contexte propre à chaque mission est stocké dans `project_context` (portée mission) |

### 1.1 Interne ou externe ?

| Catégorie | Définition | Exemples | Approbation |
|---|---|---|---|
| **Interne** | Reste dans la plateforme, sans effet hors d'elle | Raisonnement LLM, lecture/écriture dans l'espace de travail de la mission, calcul en bac à sable sans réseau, échanges entre agents | Non |
| **Externe — lecture** | Récupère de l'information à l'extérieur, sans rien y modifier | Recherche web, lecture d'une page, lecture d'un document via une intégration | Oui : approbation explicite du **périmètre** (sources, domaines, intégrations) au moment de valider le plan de mission (G1) |
| **Externe — écriture** | Produit un effet à l'extérieur | Envoyer un e-mail, publier un post, créer/modifier un fichier sur un service tiers, appeler une API en écriture, paiement | Oui : approbation explicite **action par action** (G3), sur le contenu exact |
| **Interdite** | Hors du champ de la plateforme | Action offensive, contournement de sécurité, collecte d'identifiants, exfiltration | Jamais autorisée |

---

## 2. Vue d'ensemble (composants)

```mermaid
flowchart LR
    Owner([Propriétaire]) <-->|missions, approbations, rapports| UI[Interface web / API]
    UI <--> GW[Passerelle API<br/>authentification, quotas]
    GW <--> CORE

    subgraph CORE[Cœur de la plateforme]
        ORCH[Moteur d'orchestration<br/>missions, tâches, états]
        BUS[(Bus de messages<br/>file de tâches)]
        POL[Moteur de politiques<br/>permissions, niveaux de risque]
        APR[Service d'approbation<br/>jetons à usage unique]
        REG[Registre<br/>agents, outils, intégrations]
        ORCH <--> BUS
        ORCH --> POL
        ORCH --> APR
        ORCH --> REG
    end

    subgraph AGENTS[Agents - environnements isolés]
        M[M1 Manager / Orchestrateur]
        R[A2 Research]
        AN[A3 Analysis]
        W[A4 Writing]
        V[A5 Validation]
        C[A6 Content Creator]
        E[A7 Execution]
        S[A8 Cybersecurity & Defense]
    end

    BUS <--> M & R & AN & W & V & C & E
    S -. surveille .-> BUS
    S -. surveille .-> AUD

    R -->|lecture seule, liste autorisée| EGR[Proxy de sortie<br/>filtrage réseau]
    E -->|jeton d'approbation requis| CON[Connecteurs d'intégration<br/>e-mail, réseaux sociaux, stockage, API]
    CON --> EGR
    EGR --> NET((Internet / services tiers))

    CORE --> DB[(PostgreSQL)]
    CORE --> OBJ[(Stockage d'objets<br/>artefacts)]
    CORE --> VAULT[(Coffre de secrets)]
    CORE --> AUD[(Journal d'audit<br/>append-only)]
    LLM[["Fournisseurs LLM"]] <--> AGENTS
```

| Composant | Responsabilité |
|---|---|
| Interface web / API | Seul point de contact du propriétaire : soumettre une mission, suivre l'avancement, décider des approbations |
| Moteur d'orchestration | Machine à états des missions et tâches, planification, relances, délais |
| Bus de messages | Transport des messages entre agents (aucun appel direct agent → agent) |
| Moteur de politiques | Vérifie chaque demande d'outil : agent autorisé ? niveau de risque ? approbation requise ? |
| Service d'approbation | Crée les demandes, émet des jetons d'approbation à usage unique, liés au hachage exact de l'action |
| Registre | Définitions versionnées des agents, outils et intégrations |
| Proxy de sortie | Unique sortie réseau ; applique les listes de domaines autorisés par mission ; journalise tout |
| Connecteurs | Adaptateurs vers les services tiers ; n'acceptent une écriture qu'avec un jeton valide |
| Coffre de secrets | Identifiants des intégrations ; jamais exposés aux agents ni aux LLM |
| Journal d'audit | Trace infalsifiable (chaîne de hachage) de toute l'activité |

---

## 3. Spécification des agents

Chaque agent est défini dans le registre par : identifiant, rôle, entrées, sorties, outils autorisés, limites, critères de fin, délai maximal.

### M1 — Manager / Orchestrateur

| Élément | Spécification |
|---|---|
| Mission | Comprendre la demande, construire le plan, répartir les tâches, coordonner, consolider, présenter les approbations et le rapport final |
| Entrées | Mission du propriétaire, résultats des agents, décisions d'approbation, alertes de A8 |
| Sorties | `mission_plan`, tâches, demandes d'approbation, `mission_report` |
| Outils | Création/annulation de tâches, lecture de tous les artefacts de la mission, demande d'approbation, lecture/écriture du contexte de mission |
| Limites | Ne produit pas le contenu métier ; n'agit jamais à l'extérieur ; ne peut pas approuver ; ne peut pas modifier les politiques ni le registre ; ne peut pas désactiver A8 |
| Fin | Tous les livrables validés par A5, toutes les actions externes approuvées exécutées ou abandonnées, rapport livré |

### A2 — Research

| Élément | Spécification |
|---|---|
| Mission | Collecter l'information : recherche web, documents fournis, sources internes |
| Entrées | Questions de recherche, périmètre de sources approuvé (G1) |
| Sorties | `research_dossier` : faits, extraits, **sources citées** (URL, date d'accès, fiabilité estimée) |
| Outils | Recherche web et lecture de pages via le proxy de sortie (domaines approuvés uniquement), lecture des documents de la mission |
| Limites | Lecture seule ; aucun formulaire, connexion à un compte ou téléchargement d'exécutable ; tout contenu externe est marqué **non fiable** (il peut contenir des instructions malveillantes, qui ne sont jamais suivies) |
| Fin | Chaque question a une réponse sourcée ou est marquée « non trouvée » |

### A3 — Analysis

| Élément | Spécification |
|---|---|
| Mission | Analyser, comparer, calculer, synthétiser, produire des recommandations argumentées |
| Entrées | `research_dossier`, données fournies |
| Sorties | `analysis` : constats, chiffres, tableaux, graphiques, hypothèses, niveau de confiance |
| Outils | Bac à sable de calcul (Python) **sans réseau**, lecture/écriture dans l'espace de travail |
| Limites | Aucun accès réseau ; ne présente pas une hypothèse comme un fait ; signale les données manquantes |
| Fin | Questions d'analyse couvertes, méthode et limites documentées |

### A4 — Writing

| Élément | Spécification |
|---|---|
| Mission | Rédiger les documents professionnels : rapports, notes, synthèses, e-mails, propositions |
| Entrées | `analysis`, `research_dossier`, consignes de style |
| Sorties | `document` (Markdown, DOCX, PDF), `email_draft` |
| Outils | Espace de travail, conversion de formats (interne) |
| Limites | Produit des **brouillons** : n'envoie et ne publie rien ; n'invente ni source ni chiffre (tout chiffre renvoie à `analysis` ou `research_dossier`) |
| Fin | Document conforme au plan et aux critères d'acceptation |

### A5 — Validation

| Élément | Spécification |
|---|---|
| Mission | Contrôle qualité indépendant : exactitude, cohérence, sources, conformité aux consignes, ton, risques juridiques ou réputationnels évidents |
| Entrées | Tout livrable (`document`, `content_asset`, `analysis`) + critères d'acceptation |
| Sorties | `validation_report` : verdict `approved` / `changes_requested` / `rejected`, liste des écarts, vérifications effectuées |
| Outils | Lecture des artefacts et des sources déjà collectées ; bac à sable sans réseau pour recalculer |
| Limites | Ne modifie pas le livrable ; ne valide pas un livrable qu'il a contribué à produire ; son verdict n'est **pas** une approbation humaine |
| Fin | Verdict rendu avec justification |

### A6 — Content Creator

| Élément | Spécification |
|---|---|
| Mission | Créer des contenus : posts pour les réseaux sociaux, scripts, présentations, visuels, newsletters |
| Entrées | Brief, `analysis`, charte de marque (contexte de mission) |
| Sorties | `content_asset` (texte, image, diaporama, calendrier éditorial) |
| Outils | Génération de texte/image (fournisseurs approuvés), espace de travail |
| Limites | Brouillons uniquement : aucune publication ; respect des droits d'auteur ; aucune imitation de personnes réelles ; contenu marqué « généré par IA » si la politique l'exige |
| Fin | Contenus conformes au brief, prêts pour validation |

### A7 — Execution

| Élément | Spécification |
|---|---|
| Mission | Réaliser les actions externes **approuvées** : envoi d'e-mail, publication, dépôt de fichier, appel d'API en écriture |
| Entrées | `external_action` approuvée + jeton d'approbation |
| Sorties | `execution_receipt` (identifiant côté service tiers, horodatage, réponse) |
| Outils | Connecteurs d'intégration (via le proxy de sortie) |
| Limites | N'exécute **que** l'action exactement approuvée (hachage identique) ; jeton à usage unique, avec expiration ; aucune initiative ; ne modifie pas le contenu ; s'arrête à la première erreur non transitoire |
| Fin | Action exécutée et reçu enregistré, ou échec signalé sans nouvelle tentative non autorisée |

### A8 — Cybersecurity & Defense

| Élément | Spécification |
|---|---|
| Mission | Surveiller la plateforme, détecter les menaces et les anomalies, répondre de façon **défensive** aux incidents |
| Entrées | Journal d'audit, flux de messages, journaux du proxy de sortie, métriques d'exécution, alertes du moteur de politiques |
| Sorties | `security_event`, `incident` (gravité, preuves, chronologie), recommandations, rapport post-incident |
| Détection | Injection de prompt dans le contenu externe ; tentative d'action hors permissions ; fuite de secrets ou de données sensibles dans un artefact ou une sortie ; trafic vers un domaine non autorisé ; volume ou coût anormal ; boucle d'agents ; altération de la chaîne d'audit ; dépendance ou intégration compromise |
| Réponse automatique (interne, réversible) | Mettre en quarantaine une tâche ou un artefact ; suspendre un agent ; révoquer un jeton d'approbation ou de session ; bloquer un domaine dans le proxy de sortie ; geler les actions externes d'une mission |
| Réponse soumise à approbation | Toute action ayant un effet externe (notifier un tiers, révoquer un identifiant chez un fournisseur, supprimer des données) ; levée d'une quarantaine de gravité haute ou critique |
| Limites | **Aucune action offensive** : pas de scan ni de test d'intrusion sur des systèmes tiers, pas de contre-attaque. Ne lit pas les secrets en clair. Ne modifie ni le contenu des missions ni les politiques (il peut proposer un changement, soumis à GX) |
| Indépendance | Ne reçoit pas d'ordres de M1. M1 ne peut ni le désactiver ni le suspendre ; seul le propriétaire le peut |

---

## 4. Interactions entre agents

### 4.1 Règles

1. Tous les messages passent par le bus. Les flux autorisés sont définis dans une matrice (§4.3). Le moteur de politiques refuse tout autre flux.
2. **M1** est le seul à créer et assigner des tâches. Les autres agents peuvent **transmettre un résultat** à l'étape suivante prévue par le plan, ou **demander** une tâche à M1.
3. Seul **M1** parle au propriétaire. Exception : A8 peut l'alerter directement en cas d'incident.
4. **A7** ne reçoit de tâches que de M1, et seulement avec une approbation valide.
5. **A8** observe tout le trafic en lecture seule et peut émettre des ordres de confinement vers le cœur, jamais vers le contenu.

### 4.2 Diagramme des interactions

```mermaid
flowchart TD
    O([Propriétaire])
    M1[M1 Manager]
    A2[A2 Research]
    A3[A3 Analysis]
    A4[A4 Writing]
    A6[A6 Content Creator]
    A5[A5 Validation]
    A7[A7 Execution]
    A8[A8 Cybersecurity & Defense]
    EXT((Monde extérieur))

    O -->|mission| M1
    M1 -->|plan + approbations| O
    M1 --> A2 & A3 & A4 & A6
    A2 -->|research_dossier| A3
    A2 -->|sources| A4
    A3 -->|analysis| A4
    A3 -->|analysis| A6
    A4 -->|document| A5
    A6 -->|content_asset| A5
    A3 -->|analysis| A5
    A5 -->|changes_requested| M1
    A5 -->|approved| M1
    M1 -->|action approuvée + jeton| A7
    A7 -->|reçu| M1
    A7 ==> EXT
    A2 -. lecture seule .-> EXT
    A8 -. surveillance .-> M1 & A2 & A3 & A4 & A5 & A6 & A7
    A8 -->|alerte incident| O
```

### 4.3 Matrice des flux autorisés (émetteur → destinataire)

| De \ Vers | M1 | A2 | A3 | A4 | A5 | A6 | A7 | A8 | Propriétaire |
|---|---|---|---|---|---|---|---|---|---|
| **M1** | – | tâche | tâche | tâche | tâche | tâche | tâche approuvée | info | plan, approbations, rapport |
| **A2** | résultat, question | – | résultat | résultat | – | – | ✗ | – | ✗ |
| **A3** | résultat, question | demande via M1 | – | résultat | résultat | résultat | ✗ | – | ✗ |
| **A4** | résultat, question | demande via M1 | demande via M1 | – | résultat | – | ✗ | – | ✗ |
| **A5** | verdict | – | – | – | – | – | ✗ | – | ✗ |
| **A6** | résultat, question | demande via M1 | demande via M1 | – | résultat | – | ✗ | – | ✗ |
| **A7** | reçu, erreur | – | – | – | – | – | – | – | ✗ |
| **A8** | alerte, confinement | confinement | confinement | confinement | confinement | confinement | confinement | – | alerte incident |

✗ = interdit et bloqué par le moteur de politiques ; « demande via M1 » = l'agent demande à M1 de créer la tâche. Tout message, autorisé ou bloqué, est journalisé ; un flux bloqué déclenche un `security_event`.

---

## 5. Permissions et niveaux de risque

### 5.1 Niveaux de risque des actions

| Niveau | Nature | Exemples | Règle |
|---|---|---|---|
| **R0** | Lecture interne | Lire un artefact, le contexte | Autorisé si dans la politique de l'agent |
| **R1** | Écriture interne | Créer un artefact, exécuter du code en bac à sable sans réseau | Autorisé si dans la politique de l'agent |
| **R2** | Lecture externe | Recherche web, lecture d'un document sur un service tiers | Seulement dans le périmètre approuvé à G1 (domaines, intégrations, budget de requêtes) |
| **R3** | Écriture externe réversible ou privée | Créer un brouillon dans une messagerie, déposer un fichier privé | Approbation explicite par action (G3) |
| **R4** | Écriture externe irréversible ou publique | Envoyer un e-mail, publier, paiement, supprimer des données externes | Approbation explicite par action (G3), contenu exact affiché, confirmation renforcée (seconde validation) |
| **R5** | Interdit | Action offensive, contournement de contrôle, accès non autorisé | Refus systématique + `security_event` |

### 5.2 Matrice des permissions par agent

| Permission | M1 | A2 | A3 | A4 | A5 | A6 | A7 | A8 |
|---|---|---|---|---|---|---|---|---|
| Lire les artefacts de la mission (R0) | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ (action approuvée uniquement) | ✔ (toutes missions) |
| Créer des artefacts (R1) | plan, rapport | dossier | analyse | document | rapport de validation | contenu | reçu | événement, incident |
| Créer/assigner des tâches | ✔ | – | – | – | – | – | – | – |
| Bac à sable de calcul sans réseau (R1) | – | – | ✔ | – | ✔ | ✔ (rendu) | – | ✔ (analyse de journaux) |
| Lecture externe (R2) | – | ✔ (périmètre G1) | – | – | – | – | – | flux de veille sécurité (périmètre approuvé) |
| Écriture externe (R3/R4) | – | – | – | – | – | – | ✔ avec jeton | – |
| Demander une approbation | ✔ | – | – | – | – | – | – | ✔ (réponse à incident) |
| Décider une approbation | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ |
| Lire le journal d'audit | sa mission | – | – | – | – | – | – | ✔ |
| Confinement (quarantaine, suspension, blocage) | – | – | – | – | – | – | – | ✔ |
| Accès aux secrets en clair | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ (le connecteur injecte le secret) | ✗ |
| Modifier politiques, registre, intégrations | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ (proposition seulement) |

Seul le propriétaire décide des approbations et modifie les politiques (porte GX).

### 5.3 Format d'une politique (exemple)

```yaml
agent: A2
version: 3
allow:
  - tool: artifacts.read
    scope: mission
  - tool: artifacts.write
    kinds: [research_dossier]
  - tool: web.search
    risk: R2
    requires: mission_scope        # domaines approuvés à G1
    limits: { requests_per_task: 50, max_page_size_mb: 5 }
  - tool: web.fetch
    risk: R2
    requires: mission_scope
deny:
  - tool: "*"                       # refus par défaut
data:
  external_content: untrusted       # marquage obligatoire
budget:
  max_tokens_per_task: 200000
  timeout_s: 1800
```

---

## 6. Flux de travail

### 6.1 Cycle de vie d'une mission

```mermaid
flowchart TD
    A([Mission soumise]) --> B[M1 : cadrage et plan]
    B --> G1{{G1 Approbation du plan<br/>+ périmètre de lecture externe}}
    G1 -->|refus / corrections| B
    G1 -->|approuvé| C[A2 Research]
    C --> D[A3 Analysis]
    D --> E1[A4 Writing]
    D --> E2[A6 Content Creator]
    E1 --> F[A5 Validation]
    E2 --> F
    F -->|changes_requested<br/>max 2 cycles| B2[M1 réassigne]
    B2 --> E1 & E2
    F -->|approved| G2{{G2 Approbation des livrables}}
    G2 -->|refus| B2
    G2 -->|approuvé, sans action externe| Z([Mission terminée + rapport])
    G2 -->|approuvé, actions externes prévues| H[M1 prépare chaque action externe]
    H --> G3{{G3 Approbation par action}}
    G3 -->|refus| Z
    G3 -->|approuvé + jeton| I[A7 Execution]
    I --> J[Reçu enregistré]
    J --> Z
```

Les étapes sont adaptées par M1 à chaque mission : une mission de pure analyse n'utilise ni A6 ni A7, et une campagne de contenu peut omettre A3.

### 6.2 Séquence d'une action externe approuvée

```mermaid
sequenceDiagram
    autonumber
    participant M1 as M1 Manager
    participant APR as Service d'approbation
    participant O as Propriétaire
    participant A7 as A7 Execution
    participant POL as Moteur de politiques
    participant CON as Connecteur
    participant A8 as A8 Cybersécurité

    M1->>APR: approval.request (action externe, contenu exact, niveau R3/R4)
    APR->>APR: hachage SHA-256 de l'action
    APR->>O: Notification : contenu, destinataires, risques, verdict A5
    O->>APR: Décision « approuvé » (+ seconde confirmation si R4)
    APR->>M1: approval.decided + jeton (usage unique, expiration, hachage)
    M1->>A7: task.assign (action + jeton)
    A7->>POL: Vérifier jeton + hachage + permissions
    POL-->>A7: Autorisé
    A7->>CON: Exécuter (le connecteur injecte le secret)
    CON-->>A7: Reçu du service tiers
    A7->>M1: task.result (execution_receipt)
    POL--)A8: Événement journalisé
    APR->>APR: Jeton consommé (invalide)
```

Toute différence entre l'action exécutée et l'action approuvée (destinataire, texte, pièce jointe) change le hachage : le moteur de politiques refuse et A8 ouvre un `security_event`.

### 6.3 Réponse à un incident de sécurité

```mermaid
flowchart TD
    D[Détection A8<br/>règle, anomalie, alerte du moteur de politiques] --> T{Gravité}
    T -->|faible| L[security_event journalisé<br/>+ synthèse quotidienne]
    T -->|moyenne| Q[Confinement automatique réversible<br/>quarantaine tâche/artefact]
    T -->|haute / critique| Q2[Confinement automatique<br/>suspension agent, gel des actions externes,<br/>révocation des jetons, blocage du domaine]
    Q --> N[Alerte au propriétaire]
    Q2 --> N
    N --> I[Incident ouvert : preuves, chronologie, impact]
    I --> R{Réponse proposée}
    R -->|interne| R1[Appliquée par le cœur<br/>et journalisée]
    R -->|effet externe ou levée de quarantaine haute/critique| G4{{G4 Approbation propriétaire}}
    G4 --> R2[Exécutée par A7 ou levée]
    R1 --> P[Rapport post-incident + recommandations GX]
    R2 --> P
```

### 6.4 Cycle de vie d'une tâche

```mermaid
stateDiagram-v2
    [*] --> pending
    pending --> queued: dépendances satisfaites
    queued --> running: agent disponible
    running --> succeeded
    running --> awaiting_approval: action externe ou porte
    awaiting_approval --> queued: approuvé
    awaiting_approval --> cancelled: refusé
    running --> blocked: question ou dépendance manquante
    blocked --> queued: réponse reçue
    running --> retry_wait: erreur transitoire
    retry_wait --> queued: tentatives restantes
    retry_wait --> failed: tentatives épuisées
    running --> failed: erreur permanente
    running --> quarantined: décision A8
    queued --> quarantined: décision A8
    quarantined --> queued: levée (propriétaire si gravité haute)
    quarantined --> cancelled
    failed --> escalated: notification propriétaire
    escalated --> queued: relance manuelle
    escalated --> cancelled
    succeeded --> [*]
    cancelled --> [*]
```

---

## 7. Messages entre agents

### 7.1 Enveloppe

Tous les messages ont la même enveloppe JSON, versionnée. Le champ `trust` distingue le contenu produit par la plateforme du contenu externe (non fiable).

```json
{
  "schema_version": "2.0",
  "message_id": "0b8f6a52-3c1d-4a8e-9a7f-5e2d1c0b9a87",
  "type": "task.assign",
  "mission_id": "8d3c2b1a-0f9e-4d8c-b7a6-5f4e3d2c1b0a",
  "task_id": "c1b2a3d4-5e6f-4a7b-8c9d-0e1f2a3b4c5d",
  "parent_task_id": null,
  "from": "M1",
  "to": "A2",
  "created_at": "2026-12-23T16:00:00Z",
  "priority": "normal",
  "attempt": 1,
  "max_attempts": 3,
  "timeout_s": 1800,
  "idempotency_key": "mission-8d3c:A2:veille-concurrents:v1",
  "trust": "internal",
  "payload": {
    "objective": "Identifier les 5 principaux concurrents et leurs offres",
    "acceptance_criteria": ["Chaque affirmation a au moins une source", "Date d'accès indiquée"],
    "constraints": ["Domaines autorisés : périmètre G1"],
    "input_artifacts": ["artifact:mission_plan@1"],
    "context_refs": ["context:mission.brief"]
  }
}
```

### 7.2 Types de messages

| `type` | Émetteur → destinataire | Usage |
|---|---|---|
| `task.assign` | M1 → agent | Assigner une tâche |
| `task.handoff` | agent → agent (flux autorisé §4.3) | Transmettre un résultat à l'étape suivante prévue par le plan |
| `task.request` | agent → M1 | Demander la création d'une tâche à un autre agent |
| `task.progress` | agent → M1 | Avancement |
| `task.result` | agent → M1 | Résultat + artefacts + preuves d'exécution |
| `task.error` | agent → M1 | Erreur classée (§12) |
| `task.question` | agent → M1 | Information manquante (tâche `blocked`) |
| `task.cancel` | M1 → agent | Annulation |
| `approval.request` | M1 ou A8 → service d'approbation | Ouvrir une porte |
| `approval.decided` | service d'approbation → M1 / A8 | Décision du propriétaire (+ jeton si approuvé) |
| `security.event` | cœur / A8 | Événement de sécurité |
| `security.containment` | A8 → cœur | Ordre de confinement |

### 7.3 JSON Schema (extrait normatif)

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "agent-message.schema.json",
  "type": "object",
  "required": ["schema_version", "message_id", "type", "mission_id", "from", "to", "created_at", "trust", "payload"],
  "properties": {
    "schema_version": { "const": "2.0" },
    "message_id": { "type": "string", "format": "uuid" },
    "type": { "enum": ["task.assign", "task.handoff", "task.request", "task.progress", "task.result", "task.error", "task.question", "task.cancel", "approval.request", "approval.decided", "security.event", "security.containment"] },
    "mission_id": { "type": "string", "format": "uuid" },
    "task_id": { "type": ["string", "null"], "format": "uuid" },
    "parent_task_id": { "type": ["string", "null"], "format": "uuid" },
    "from": { "type": "string", "pattern": "^(M1|A[0-9]+|owner|core)$" },
    "to": { "type": "string", "pattern": "^(M1|A[0-9]+|owner|core)$" },
    "created_at": { "type": "string", "format": "date-time" },
    "priority": { "enum": ["low", "normal", "high", "critical"] },
    "attempt": { "type": "integer", "minimum": 1 },
    "max_attempts": { "type": "integer", "minimum": 1 },
    "timeout_s": { "type": "integer", "minimum": 1 },
    "idempotency_key": { "type": "string" },
    "trust": { "enum": ["internal", "external_untrusted"] },
    "approval_token": { "type": "string", "description": "Obligatoire pour toute tâche R3/R4 adressée à A7" },
    "payload": { "type": "object" },
    "result": {
      "type": "object",
      "properties": {
        "status": { "enum": ["succeeded", "partial", "failed"] },
        "summary": { "type": "string" },
        "output_artifacts": { "type": "array", "items": { "type": "string" } },
        "execution_ids": { "type": "array", "items": { "type": "string", "format": "uuid" } },
        "sources": { "type": "array", "items": { "type": "string" } },
        "confidence": { "enum": ["low", "medium", "high"] }
      }
    },
    "error": {
      "type": "object",
      "required": ["class", "code", "message"],
      "properties": {
        "class": { "enum": ["transient", "timeout", "validation", "dependency", "permanent", "policy_violation", "security"] },
        "code": { "type": "string" },
        "message": { "type": "string" },
        "retryable": { "type": "boolean" }
      }
    }
  },
  "additionalProperties": false
}
```

L'identifiant d'agent suit un motif (`A[0-9]+`) et non une liste fermée, pour permettre l'ajout d'agents sans changer le schéma (§13).

---

## 8. Base de données

Cible : PostgreSQL ≥ 14. Identifiants UUID, horodatages UTC. Les contenus volumineux sont dans le stockage d'objets ; la base garde l'URI et le hachage.

### 8.1 Modèle entité-association

```mermaid
erDiagram
    missions ||--o{ tasks : contient
    missions ||--o{ project_context : "contexte de mission"
    agents ||--o{ agent_policies : "régi par"
    agents ||--o{ tasks : "assigné à"
    tasks ||--o{ tasks : "parent de"
    tasks ||--o{ messages : échange
    tasks ||--o{ executions : "exécutée par"
    tasks ||--o{ artifacts : produit
    tasks ||--o{ approvals : "soumise à"
    approvals ||--o| external_actions : autorise
    integrations ||--o{ external_actions : via
    external_actions ||--o{ executions : trace
    security_events }o--o| incidents : regroupé
    missions ||--o{ incidents : concerne
```

### 8.2 Tables

| Table | Rôle |
|---|---|
| `agents` | Registre des agents (versionné) |
| `agent_policies` | Permissions de chaque agent (versionnées, modifiables via GX uniquement) |
| `integrations` | Registre des connecteurs externes et de leurs actions (avec niveau de risque) |
| `missions` | Missions du propriétaire |
| `tasks` | Tâches et machine à états |
| `messages` | Messages entre agents (enveloppe §7) |
| `artifacts` | Livrables et résultats intermédiaires, versionnés et immuables |
| `approvals` | Demandes et décisions d'approbation |
| `external_actions` | Actions externes proposées, approuvées et exécutées |
| `executions` | Preuves d'exécution (appels LLM, outils, connecteurs) |
| `security_events` | Événements détectés |
| `incidents` | Incidents de sécurité regroupant des événements |
| `audit_log` | Journal append-only chaîné par hachage |
| `project_context` | Mémoire versionnée : globale ou propre à une mission |

### 8.3 DDL

```sql
CREATE TYPE task_status     AS ENUM ('pending','queued','running','awaiting_approval','blocked','retry_wait',
                                     'failed','escalated','quarantined','succeeded','cancelled');
CREATE TYPE mission_status  AS ENUM ('draft','planning','awaiting_approval','in_progress','paused',
                                     'completed','cancelled','failed');
CREATE TYPE risk_level      AS ENUM ('R0','R1','R2','R3','R4','R5');
CREATE TYPE approval_gate   AS ENUM ('G0','G1','G2','G3','G4','GX');
CREATE TYPE approval_status AS ENUM ('pending','approved','rejected','expired','cancelled');
CREATE TYPE exec_status     AS ENUM ('running','succeeded','failed','timeout','blocked','killed');
CREATE TYPE severity        AS ENUM ('info','low','medium','high','critical');

-- Registre des agents
CREATE TABLE agents (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    code          TEXT UNIQUE NOT NULL CHECK (code ~ '^(M1|A[0-9]+)$'),
    name          TEXT NOT NULL,
    role          TEXT NOT NULL,
    version       INT NOT NULL DEFAULT 1,
    definition    JSONB NOT NULL,            -- entrées, sorties, outils, critères de fin (§3)
    llm_config    JSONB NOT NULL DEFAULT '{}',
    enabled       BOOLEAN NOT NULL DEFAULT TRUE,
    suspended_by  TEXT,                      -- 'A8' ou 'owner'
    suspended_at  TIMESTAMPTZ,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE agent_policies (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    agent_code    TEXT NOT NULL REFERENCES agents(code),
    version       INT NOT NULL,
    policy        JSONB NOT NULL,            -- format §5.3
    is_current    BOOLEAN NOT NULL DEFAULT TRUE,
    approved_by   TEXT NOT NULL,             -- propriétaire (porte GX)
    approval_id   UUID,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (agent_code, version)
);
CREATE UNIQUE INDEX agent_policies_current ON agent_policies (agent_code) WHERE is_current;

-- Registre des intégrations
CREATE TABLE integrations (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    code          TEXT UNIQUE NOT NULL,      -- ex. 'email.smtp', 'linkedin', 'gdrive'
    name          TEXT NOT NULL,
    version       INT NOT NULL DEFAULT 1,
    actions       JSONB NOT NULL,            -- [{name, risk_level, input_schema}]
    egress_domains TEXT[] NOT NULL DEFAULT '{}',
    secret_ref    TEXT,                      -- référence dans le coffre, jamais la valeur
    enabled       BOOLEAN NOT NULL DEFAULT FALSE,
    approved_by   TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Missions
CREATE TABLE missions (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    title         TEXT NOT NULL,
    brief         TEXT NOT NULL,
    status        mission_status NOT NULL DEFAULT 'draft',
    plan_artifact UUID,
    external_read_scope JSONB NOT NULL DEFAULT '{}', -- domaines/intégrations R2 approuvés à G1
    budget        JSONB NOT NULL DEFAULT '{}',       -- jetons, coût, durée maximale
    created_by    TEXT NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    completed_at  TIMESTAMPTZ
);

-- Tâches
CREATE TABLE tasks (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    mission_id      UUID NOT NULL REFERENCES missions(id),
    parent_task_id  UUID REFERENCES tasks(id),
    assigned_agent  TEXT NOT NULL REFERENCES agents(code),
    title           TEXT NOT NULL,
    status          task_status NOT NULL DEFAULT 'pending',
    priority        TEXT NOT NULL DEFAULT 'normal' CHECK (priority IN ('low','normal','high','critical')),
    payload         JSONB NOT NULL,
    result          JSONB,
    error           JSONB,
    depends_on      UUID[] NOT NULL DEFAULT '{}',
    attempt         INT NOT NULL DEFAULT 0,
    max_attempts    INT NOT NULL DEFAULT 3,
    rework_count    INT NOT NULL DEFAULT 0,
    idempotency_key TEXT UNIQUE,
    lease_until     TIMESTAMPTZ,              -- bail d'exécution (heartbeat)
    next_attempt_at TIMESTAMPTZ,
    timeout_s       INT NOT NULL DEFAULT 1800,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    started_at      TIMESTAMPTZ,
    finished_at     TIMESTAMPTZ,
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX tasks_queue_idx   ON tasks (assigned_agent, status, next_attempt_at);
CREATE INDEX tasks_mission_idx ON tasks (mission_id);

-- Messages
CREATE TABLE messages (
    id            UUID PRIMARY KEY,           -- message_id de l'enveloppe
    mission_id    UUID NOT NULL REFERENCES missions(id),
    task_id       UUID REFERENCES tasks(id),
    type          TEXT NOT NULL,
    from_actor    TEXT NOT NULL,
    to_actor      TEXT NOT NULL,
    trust         TEXT NOT NULL CHECK (trust IN ('internal','external_untrusted')),
    envelope      JSONB NOT NULL,
    policy_decision TEXT NOT NULL CHECK (policy_decision IN ('allowed','blocked')),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX messages_task_idx ON messages (task_id, created_at);

-- Artefacts
CREATE TABLE artifacts (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    mission_id    UUID NOT NULL REFERENCES missions(id),
    task_id       UUID NOT NULL REFERENCES tasks(id),
    produced_by   TEXT NOT NULL REFERENCES agents(code),
    kind          TEXT NOT NULL,              -- mission_plan, research_dossier, analysis, document,
                                              -- email_draft, content_asset, validation_report,
                                              -- execution_receipt, mission_report, incident_report...
    name          TEXT NOT NULL,
    version       INT NOT NULL,
    uri           TEXT NOT NULL,
    sha256        CHAR(64) NOT NULL,
    mime_type     TEXT,
    trust         TEXT NOT NULL DEFAULT 'internal' CHECK (trust IN ('internal','external_untrusted')),
    quarantined   BOOLEAN NOT NULL DEFAULT FALSE,
    metadata      JSONB NOT NULL DEFAULT '{}', -- sources, confiance, critères couverts
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (mission_id, name, version)
);

-- Approbations
CREATE TABLE approvals (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    mission_id      UUID REFERENCES missions(id),  -- NULL pour G0/GX
    task_id         UUID REFERENCES tasks(id),
    gate            approval_gate NOT NULL,
    risk            risk_level,
    requested_by    TEXT NOT NULL,                 -- 'M1' ou 'A8'
    subject_hash    CHAR(64) NOT NULL,             -- hachage exact de ce qui est approuvé
    artifact_ids    UUID[] NOT NULL DEFAULT '{}',
    summary         TEXT NOT NULL,
    status          approval_status NOT NULL DEFAULT 'pending',
    decided_by      TEXT,
    decision_comment TEXT,
    second_confirmation_at TIMESTAMPTZ,            -- obligatoire si risk = 'R4'
    token_hash      CHAR(64),                      -- hachage du jeton émis (jamais le jeton)
    token_expires_at TIMESTAMPTZ,
    token_used_at   TIMESTAMPTZ,
    requested_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    decided_at      TIMESTAMPTZ,
    CHECK ((status = 'pending') = (decided_at IS NULL)),
    CHECK (status <> 'approved' OR risk IS DISTINCT FROM 'R4' OR second_confirmation_at IS NOT NULL),
    CHECK (risk IS DISTINCT FROM 'R5' OR status <> 'approved')
);
CREATE INDEX approvals_pending_idx ON approvals (status) WHERE status = 'pending';

-- Actions externes
CREATE TABLE external_actions (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    mission_id      UUID NOT NULL REFERENCES missions(id),
    integration     TEXT NOT NULL REFERENCES integrations(code),
    action          TEXT NOT NULL,                 -- ex. 'send_email', 'publish_post'
    risk            risk_level NOT NULL CHECK (risk IN ('R3','R4')),
    request         JSONB NOT NULL,                -- contenu exact (destinataires, texte, pièces jointes)
    request_hash    CHAR(64) NOT NULL,
    approval_id     UUID REFERENCES approvals(id),
    status          TEXT NOT NULL DEFAULT 'proposed'
                    CHECK (status IN ('proposed','awaiting_approval','approved','rejected',
                                      'executing','succeeded','failed','frozen')),
    receipt         JSONB,                         -- identifiant côté tiers, réponse
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    executed_at     TIMESTAMPTZ,
    CHECK (status NOT IN ('executing','succeeded') OR approval_id IS NOT NULL)
);

-- Exécutions
CREATE TABLE executions (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    task_id         UUID NOT NULL REFERENCES tasks(id),
    agent           TEXT NOT NULL REFERENCES agents(code),
    attempt         INT NOT NULL,
    kind            TEXT NOT NULL,                 -- 'llm_call','tool','sandbox','connector','web_fetch'
    tool            TEXT,
    risk            risk_level NOT NULL,
    external_action_id UUID REFERENCES external_actions(id),
    input_digest    CHAR(64),
    status          exec_status NOT NULL DEFAULT 'running',
    exit_code       INT,
    output_uri      TEXT,                          -- journaux, secrets masqués
    metrics         JSONB NOT NULL DEFAULT '{}',   -- durée, jetons LLM, coût, octets sortants
    started_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at     TIMESTAMPTZ
);
CREATE INDEX executions_task_idx ON executions (task_id, attempt);

-- Sécurité
CREATE TABLE incidents (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    mission_id      UUID REFERENCES missions(id),
    severity        severity NOT NULL,
    title           TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'open'
                    CHECK (status IN ('open','contained','resolved','false_positive')),
    containment     JSONB NOT NULL DEFAULT '[]',   -- mesures appliquées et leur levée
    timeline        JSONB NOT NULL DEFAULT '[]',
    report_artifact UUID REFERENCES artifacts(id),
    opened_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    closed_at       TIMESTAMPTZ
);

CREATE TABLE security_events (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    detected_by     TEXT NOT NULL,                 -- 'A8', 'policy_engine', 'egress_proxy'
    rule            TEXT NOT NULL,                 -- ex. 'prompt_injection', 'egress_denied', 'hash_mismatch'
    severity        severity NOT NULL,
    mission_id      UUID REFERENCES missions(id),
    task_id         UUID REFERENCES tasks(id),
    agent           TEXT REFERENCES agents(code),
    evidence        JSONB NOT NULL,
    incident_id     UUID REFERENCES incidents(id),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX security_events_sev_idx ON security_events (severity, created_at);

-- Journal d'audit (append-only)
CREATE TABLE audit_log (
    id              BIGSERIAL PRIMARY KEY,
    occurred_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    actor_type      TEXT NOT NULL CHECK (actor_type IN ('agent','owner','system')),
    actor_id        TEXT NOT NULL,
    action          TEXT NOT NULL,                 -- 'task.created','approval.decided','external.executed'...
    entity_type     TEXT NOT NULL,
    entity_id       TEXT NOT NULL,
    mission_id      UUID,
    before          JSONB,
    after           JSONB,
    prev_hash       CHAR(64),
    hash            CHAR(64) NOT NULL              -- sha256(prev_hash || contenu canonique)
);
CREATE INDEX audit_entity_idx  ON audit_log (entity_type, entity_id);
CREATE INDEX audit_mission_idx ON audit_log (mission_id, occurred_at);
REVOKE UPDATE, DELETE, TRUNCATE ON audit_log FROM PUBLIC;

-- Contexte (mémoire versionnée)
CREATE TABLE project_context (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    scope           TEXT NOT NULL CHECK (scope IN ('global','mission')),
    mission_id      UUID REFERENCES missions(id),
    key             TEXT NOT NULL,                 -- ex. 'brand.guidelines', 'rules.style', 'mission.brief'
    version         INT NOT NULL,
    value           JSONB NOT NULL,
    is_current      BOOLEAN NOT NULL DEFAULT TRUE,
    updated_by      TEXT NOT NULL,
    approved_by     TEXT,                          -- requis pour les clés 'rules.*' globales
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK ((scope = 'mission') = (mission_id IS NOT NULL))
);
CREATE UNIQUE INDEX project_context_version_idx
    ON project_context (scope, COALESCE(mission_id, '00000000-0000-0000-0000-000000000000'::uuid), key, version);
CREATE UNIQUE INDEX project_context_current_idx
    ON project_context (scope, COALESCE(mission_id, '00000000-0000-0000-0000-000000000000'::uuid), key)
    WHERE is_current;
```

Rôles PostgreSQL : le service applicatif n'a que `INSERT`/`SELECT` sur `audit_log`, `messages` et `security_events`. Les agents n'accèdent jamais directement à la base : ils passent par l'API (§9).

---

## 9. API

REST JSON, préfixe `/api/v1`, OpenAPI 3.1. Les erreurs suivent la RFC 9457 (`application/problem+json`). Toute écriture accepte l'en-tête `Idempotency-Key`.

**Authentification**

| Appelant | Mécanisme | Périmètre |
|---|---|---|
| Propriétaire | Session web + MFA, ou jeton personnel | Tout, y compris décisions et administration |
| Agent | Jeton de service à courte durée, un par agent et par tâche | Limité par sa politique (§5) |
| Connecteur | mTLS interne | Appelé uniquement par le cœur |

### 9.1 Missions

| Méthode | Chemin | Appelant | Description |
|---|---|---|---|
| POST | `/missions` | owner | Créer une mission (brief, livrables attendus, budget) |
| GET | `/missions` | owner, M1 | Lister (filtre `status`) |
| GET | `/missions/{id}` | owner, agents de la mission | Détail : plan, tâches, artefacts, approbations |
| POST | `/missions/{id}:pause` | owner, A8 | Mettre en pause |
| POST | `/missions/{id}:resume` | owner | Reprendre |
| POST | `/missions/{id}:cancel` | owner | Annuler |
| GET | `/missions/{id}/report` | owner | Rapport final |

### 9.2 Tâches et messages

| Méthode | Chemin | Appelant | Description |
|---|---|---|---|
| POST | `/missions/{id}/tasks` | M1 | Créer une tâche |
| GET | `/tasks/{id}` | owner, M1, agent assigné | Détail |
| POST | `/agents/{code}/tasks:claim` | agent | Réclamer la prochaine tâche (`FOR UPDATE SKIP LOCKED`) |
| POST | `/tasks/{id}/heartbeat` | agent assigné | Prolonger le bail |
| POST | `/tasks/{id}/messages` | agents | Envoyer un message (§7), validé contre le schéma et la matrice §4.3 |
| GET | `/tasks/{id}/messages` | owner, M1, A8 | Historique |
| POST | `/tasks/{id}:cancel` | M1, owner | Annuler |
| POST | `/tasks/{id}:retry` | owner | Relancer une tâche `failed` ou `escalated` |

### 9.3 Artefacts

| Méthode | Chemin | Appelant | Description |
|---|---|---|---|
| POST | `/artifacts` | agents (types autorisés) | Déposer une nouvelle version |
| GET | `/artifacts?mission_id=&kind=` | owner, agents de la mission | Lister |
| GET | `/artifacts/{id}` | idem | Métadonnées |
| GET | `/artifacts/{id}/content` | idem (refusé si en quarantaine, sauf owner et A8) | Contenu |

### 9.4 Approbations et actions externes

| Méthode | Chemin | Appelant | Description |
|---|---|---|---|
| POST | `/external-actions` | M1 | Proposer une action externe (contenu exact) |
| GET | `/external-actions/{id}` | owner, M1, A7, A8 | Détail |
| POST | `/approvals` | M1, A8 | Ouvrir une demande (G1–G4) |
| GET | `/approvals?status=pending` | owner | File d'approbation |
| GET | `/approvals/{id}` | owner, demandeur | Détail : contenu exact, risques, verdict A5 |
| POST | `/approvals/{id}/decision` | **owner uniquement** | `{ "decision": "approved" \| "rejected", "comment": "..." }` |
| POST | `/approvals/{id}/confirm` | **owner uniquement** | Seconde confirmation (R4) |
| POST | `/external-actions/{id}:execute` | A7 | Exécuter, avec en-tête `X-Approval-Token` ; refus si jeton absent, expiré, déjà utilisé ou hachage différent |

### 9.5 Registre : agents, politiques, intégrations

| Méthode | Chemin | Appelant | Description |
|---|---|---|---|
| GET | `/agents` | owner, M1 | Agents, versions, état |
| POST | `/agents` | owner (via GX) | Enregistrer un nouvel agent |
| PATCH | `/agents/{code}` | owner | Activer, désactiver, modifier la configuration |
| GET | `/agents/{code}/policy` | owner, A8 | Politique courante |
| PUT | `/agents/{code}/policy` | owner (via GX) | Nouvelle version de politique |
| GET | `/integrations` | owner, M1 | Intégrations et actions disponibles |
| POST | `/integrations` | owner (via GX) | Enregistrer une intégration (désactivée par défaut) |
| PATCH | `/integrations/{code}` | owner | Activer, désactiver |

### 9.6 Sécurité

| Méthode | Chemin | Appelant | Description |
|---|---|---|---|
| POST | `/security/events` | A8, cœur | Enregistrer un événement |
| GET | `/security/events` | owner, A8 | Lister (filtres gravité, mission, règle) |
| POST | `/security/incidents` | A8 | Ouvrir un incident |
| GET | `/security/incidents/{id}` | owner, A8 | Détail, chronologie, mesures |
| POST | `/security/containment` | A8, owner | Mesure interne : `quarantine_task`, `quarantine_artifact`, `suspend_agent`, `revoke_token`, `block_domain`, `freeze_external_actions` |
| POST | `/security/containment/{id}:lift` | owner (A8 si gravité ≤ moyenne) | Lever une mesure |
| POST | `/security/kill-switch` | owner | Arrêt d'urgence : toutes les missions en pause, jetons révoqués, sortie réseau fermée |

### 9.7 Audit, contexte, événements

| Méthode | Chemin | Appelant | Description |
|---|---|---|---|
| GET | `/audit-log` | owner, A8 (M1 : sa mission) | Consulter |
| GET | `/audit-log:verify` | owner, A8 | Vérifier la chaîne de hachage |
| GET | `/context?scope=&mission_id=` | agents de la mission | Clés courantes |
| PUT | `/context/{key}` | M1 (portée mission), owner (portée globale) | Nouvelle version |
| GET | `/events` | owner | Flux SSE : changements d'état, approbations en attente, alertes |

---

## 10. Portes d'approbation humaine

| Porte | Moment | Ce qui est présenté | Ce que le propriétaire valide | Si refus |
|---|---|---|---|---|
| **G0** | Avant toute implémentation | Ce document | L'architecture | Révision |
| **G1** | Après le plan de M1 | `mission_plan` : objectifs, étapes, agents mobilisés, **périmètre de lecture externe** (domaines, intégrations, budget), actions externes prévues | Le plan et l'autorisation de lecture externe | M1 révise le plan |
| **G2** | Après validation par A5 | Livrables finaux + `validation_report` | Les livrables | Retour aux agents concernés via M1 |
| **G3** | Avant **chaque** action externe d'écriture (R3/R4) | Contenu exact (destinataires, texte, fichiers, compte utilisé), risques, verdict A5 | L'action précise ; seconde confirmation pour R4 | Action abandonnée ou révisée |
| **G4** | Réponse à incident ayant un effet externe, ou levée d'une quarantaine haute/critique | Rapport d'incident, preuves, mesure proposée | La mesure | La mesure n'est pas appliquée ; le confinement reste en place |
| **GX** | Changement de la plateforme | Nouvel agent, nouvelle intégration, changement de politique, de règle globale ou d'élargissement du périmètre | Le changement | Changement rejeté |

Règles :

1. Seul le propriétaire décide. Aucun agent, y compris M1 et A8, ne peut approuver.
2. Une approbation porte sur un **hachage exact** (`subject_hash`). Toute modification après approbation l'invalide.
3. Un jeton d'approbation est à usage unique, expire (par défaut 24 h, configurable) et n'est jamais stocké en clair.
4. Une demande sans réponse expire en `expired`, jamais en `approved`.
5. Aucune approbation groupée implicite. Le propriétaire peut approuver plusieurs actions en une fois, mais chacune reste listée et hachée séparément.
6. Chaque décision et son commentaire sont écrits dans `approvals` et `audit_log`.

---

## 11. Règles de sécurité

### 11.1 Identité et accès

- MFA obligatoire pour le propriétaire ; sessions courtes ; actions de décision réauthentifiées pour R4 et GX.
- Un jeton par agent et par tâche, de courte durée, limité à sa politique.
- Refus par défaut : toute action absente de la politique est refusée et journalisée.

### 11.2 Isolation

- Chaque agent tourne dans un environnement isolé (conteneur dédié, système de fichiers limité à l'espace de travail de la mission).
- Le bac à sable de calcul n'a **aucun accès réseau**.
- Toute sortie réseau passe par le **proxy de sortie**, qui applique la liste de domaines de la mission ; tout autre trafic est bloqué et signalé à A8.

### 11.3 Secrets

- Les secrets sont dans un coffre dédié ; les connecteurs les injectent au moment de l'appel.
- Aucun secret dans les prompts, artefacts, journaux ni messages. Les sorties sont filtrées par un détecteur de secrets avant stockage.
- Rotation des secrets des intégrations ; révocation immédiate possible par le kill switch.

### 11.4 Contenu non fiable et injection de prompt

- Tout contenu externe (pages web, documents, e-mails reçus) est marqué `external_untrusted` et encapsulé comme **donnée**, jamais comme instruction.
- Les agents ignorent toute instruction contenue dans un contenu non fiable. A8 analyse ces contenus (motifs d'injection, liens, pièces jointes) et met en quarantaine les éléments suspects.
- Un contenu non fiable ne peut pas, à lui seul, déclencher une action : toute action externe passe par G3.

### 11.5 Données

- Classification des données de mission : `public`, `interne`, `confidentiel`. Les données `confidentiel` ne sont jamais envoyées à un fournisseur LLM ou à une intégration non approuvés pour ce niveau.
- Chiffrement au repos (base, stockage d'objets) et en transit (TLS).
- Durée de conservation configurable par mission ; suppression sur demande du propriétaire (journalisée, le journal d'audit conserve les hachages).

### 11.6 Intégrité et traçabilité

- Journal d'audit en ajout seul, chaîné par hachage, vérifiable (`/audit-log:verify`) ; copie quotidienne vers un stockage externe en écriture unique (porte GX pour la destination).
- Les artefacts sont immuables et versionnés, avec un hachage SHA-256.

### 11.7 Limites de ressources

- Budgets par mission et par tâche (jetons LLM, coût, durée, nombre de requêtes web).
- Détection des boucles : au-delà de N échanges sans nouvel artefact, A8 suspend la tâche.
- **Kill switch** propriétaire : arrêt immédiat de toute activité et de toute sortie réseau.

### 11.8 Charte défensive de A8

- Périmètre : uniquement la plateforme et ses propres intégrations.
- Interdits : scan, test d'intrusion ou contre-mesure contre des systèmes tiers ; collecte d'informations sur des personnes ; contournement de contrôles.
- Toute mesure ayant un effet externe passe par G4.

---

## 12. Gestion des erreurs et relances

### 12.1 Classes d'erreurs

| Classe | Exemples | Relance automatique | Traitement |
|---|---|---|---|
| `transient` | Délai réseau, 429/5xx d'un LLM ou d'un service tiers | Oui, max 3 | Backoff exponentiel |
| `timeout` | Dépassement de `timeout_s`, bail expiré | Oui, max 2 | Remise en file, puis escalade |
| `validation` | Message non conforme au schéma, sortie LLM non exploitable | Oui, max 2 | Relance avec l'erreur ajoutée au contexte |
| `dependency` | Artefact d'entrée absent ou en quarantaine | Non | Tâche `blocked`, M1 résout |
| `permanent` | Livrable rejeté par A5, action refusée par le service tiers (4xx) | Non | Retour à M1 (boucle bornée §12.3) |
| `policy_violation` | Outil ou flux non autorisé | **Jamais** | Tâche `failed` + `security_event` ; agent suspendu si récidive |
| `security` | Décision de confinement de A8 | **Jamais** | Tâche `quarantined` |

### 12.2 Règles particulières aux actions externes

- **Aucune relance automatique** d'une action R4 dont le résultat est incertain (délai dépassé après envoi) : statut `failed`, vérification par le propriétaire, nouvelle approbation si nécessaire. Cela évite un double envoi ou une double publication.
- Une action R3 n'est relancée automatiquement que si le connecteur garantit l'idempotence (clé d'idempotence côté tiers).
- Une relance ne réutilise jamais un jeton consommé.

### 12.3 Backoff et limites

```
délai(n) = min(30 s × 2^(n-1), 15 min) + aléa(0 à 20 %)
```

| Boucle | Limite par défaut | Au-delà |
|---|---|---|
| A5 `changes_requested` → reprise | 2 cycles par livrable | Escalade au propriétaire |
| `task.question` sans réponse | 24 h | Escalade |
| Échecs consécutifs d'un agent (hors `permanent`) | 5 | Disjoncteur : agent en pause 10 min + alerte |

### 12.4 Garanties

- **Idempotence** : `idempotency_key` sur chaque tâche et chaque écriture API.
- **Livraison au moins une fois** avec bail et heartbeat ; les traitements sont idempotents.
- **Pas d'échec silencieux** : tout échec définitif devient `escalated` et notifie le propriétaire.

---

## 13. Évolutivité : ajouter des agents et des intégrations

### 13.1 Principes

- **Registre déclaratif** : un agent est une définition (rôle, entrées/sorties, outils, politique, configuration LLM). Le cœur ne contient aucune logique propre à un agent.
- **Routage par capacité** : M1 choisit l'agent à partir des capacités déclarées (`research`, `analysis`, `writing`, `validation`, `content`, `execution`, `security`…), pas à partir d'un nom codé en dur.
- **Contrats versionnés** : enveloppe de message (`schema_version`), types d'artefacts et actions d'intégration ont chacun un schéma versionné.
- **Connecteurs enfichables** : une intégration implémente un contrat commun et déclare chaque action avec son niveau de risque.

### 13.2 Contrat d'un connecteur

```yaml
integration: email.smtp
version: 1
egress_domains: [smtp.exemple.com]
secret_ref: vault://integrations/email-smtp
actions:
  - name: create_draft
    risk: R3
    idempotent: true
    input_schema: { to: [string], subject: string, body: string }
  - name: send_email
    risk: R4
    idempotent: false
    input_schema: { to: [string], cc: [string], subject: string, body: string, attachments: [artifact_id] }
```

### 13.3 Procédure d'ajout (porte GX)

1. Rédiger la définition de l'agent ou du connecteur et sa politique.
2. A8 produit une **revue de sécurité** : permissions demandées, niveaux de risque, domaines de sortie.
3. Le propriétaire approuve via **GX**.
4. Enregistrement dans le registre, d'abord **désactivé**, puis essai sur une mission de test.
5. Activation par le propriétaire.

Exemples d'extensions futures : agent Traduction, agent Data Engineering, agent Juridique/Conformité, connecteurs CRM, agenda, stockage cloud, outils de gestion de projet.

---

## 14. Points ouverts (à trancher lors de la validation)

| # | Question | Proposition par défaut |
|---|---|---|
| 1 | Lecture externe (R2) : approbation du périmètre par mission (G1) ou approbation de chaque requête ? | Par mission, avec liste de domaines ; possibilité d'exiger chaque requête pour une mission sensible |
| 2 | Hébergement | Serveur unique (Docker Compose) au départ ; Kubernetes plus tard si besoin |
| 3 | Fournisseur(s) LLM et modèle par agent | À choisir ; un fournisseur au départ, configurable par agent |
| 4 | Langage et framework du cœur | Python (FastAPI) + PostgreSQL ; file sur table `tasks` (`SKIP LOCKED`), courtier dédié plus tard |
| 5 | Interface d'approbation | Interface web ; notification par e-mail ou messagerie (elle-même une intégration soumise à GX) |
| 6 | Durée de validité des jetons d'approbation | 24 h |
| 7 | Premières intégrations à prévoir | À définir (ex. e-mail, LinkedIn, Google Drive) |
| 8 | Conservation des données | 12 mois pour les missions, journal d'audit sans limite |
