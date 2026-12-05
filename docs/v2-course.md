# Pékin Express LoL — v2 « la course par étapes » : spécification

Document de référence de la v2. Tout ce qui n'est pas décrit ici garde le comportement de la v1
(LP nets, double LP retiré, remakes exclus, abandons, palmarès, bot Discord, présence…).

## 1. Le format

- Un challenge a un **format** : `classic` (v1, inchangé) ou `race` (v2). `Challenge.format`,
  défaut `classic` pour une ligne existante (l'édition 1 reste intacte) ; une base neuve et la
  réinitialisation créent un challenge `race` (choix proposé dans la fenêtre « Réinitialiser »).
- **Toujours en duo** (format `race`) : une partie ne compte que si **les deux joueurs du duo** y
  sont, **dans la même équipe** (`MatchParticipant.team_side` égal et connu), en **Solo/Duo**
  (`queue == SOLO`), hors remake. Une partie jouée seul, en Flex ou contre son coéquipier ne
  compte pas (ni LP, ni stats, ni mission, ni monument).
- **Étapes** : N étapes (défaut 5), chacune une fenêtre `[starts_at, ends_at)` (défaut un soir,
  18:00 → 00:00, fuseau `Settings.tz`). Une partie compte pour l'étape où elle **se termine**
  (`game_end_of`). Une partie terminée hors de toute étape ne compte pas.
- **Quota** : `Challenge.games_per_day` = parties **par duo et par étape** (défaut 10) ; les
  premières parties en duo (ordre de fin) comptent, les suivantes sont « hors quota ». Le joker
  v1 reste : un joker activé le jour de l'étape ajoute `joker_extra_games` parties pour les
  parties terminées après son activation (même règle que `split_daily_quota`).
- La fenêtre du challenge (`start_at`, `end_at`) suit les étapes : `start_at` = début de
  l'étape 1, `end_at` = fin de la dernière (recalculés à chaque modification des étapes tant
  que le challenge n'est pas terminé). « Démarrer » reste nécessaire (statut `running`).

## 2. Les points

- **LP d'étape d'un duo** = somme, sur ses parties comptées de l'étape, de `counted_lp` des deux
  joueurs (double LP déjà retiré). Un `lp_change` inconnu compte 0 et marque l'étape
  `lp_pending` pour ce duo (affiché « LP en attente »).
- **Classement d'étape** : les duos qui ont joué au moins une partie comptée, triés par LP
  d'étape décroissants, puis victoires comptées décroissantes, puis `Team.slot`. Points de place
  : barème `Challenge.stage_points` (JSON, défaut `[10, 7, 5, 3, 2, 1]`) ; au-delà de la liste :
  0. Un duo **qui n'a pas joué** ne marque rien et apparaît après les autres (« pas joué »).
- **Mission du soir** : `+Challenge.mission_points` (défaut 3) pour **chaque** duo qui la réussit
  dans une partie comptée de l'étape.
- **Monument** : `+Challenge.monument_points` (défaut 10) pour le **premier** duo qui réussit la
  quête dans une partie comptée de l'étape (le premier = `game_end` le plus tôt de la partie qui
  la valide ; deux duos validés par des parties terminées à la même seconde se le partagent).
  Une seule conquête par monument ; personne → « invaincu ».
- **Points d'étape** = place + mission + monument. **Classement général** = somme des points
  des étapes (terminées et en cours, ces dernières « provisoires »), départage : nombre
  d'étapes gagnées (1re place), puis somme des LP d'étape, puis `slot`.
- Une étape est **provisoire** jusqu'à `ends_at + 30 min` (les derniers résultats Riot
  arrivent), puis **définitive**.

## 3. Missions (catalogue `app/services/missions.py`)

Une mission = `key`, `title`, `description` (FR, une phrase « Gagnez … »), et un test sur une
partie comptée du duo (les deux lignes `MatchParticipant` + l'historique). Réussie si **une**
partie comptée de l'étape la valide. Catalogue :

| key | description |
|---|---|
| `new_champion` | Gagnez une partie avec un champion que l'un de vous n'a jamais joué pendant le challenge (aucune partie Solo/Duo enregistrée de ce joueur sur ce champion avant celle-ci, depuis `start_at`). |
| `both_kda` | Gagnez une partie où vous avez tous les deux un KDA d'au moins 4. |
| `first_blood` | Gagnez une partie où l'un de vous fait le premier sang. |
| `long_win` | Gagnez une partie de plus de 35 minutes. |
| `fast_win` | Gagnez une partie en moins de 25 minutes. |
| `vision_win` | Gagnez une partie où l'un de vous dépasse 60 de score de vision. |
| `damage_win` | Gagnez une partie où l'un de vous fait au moins 35 % des dégâts de son équipe. |
| `kp_win` | Gagnez une partie avec au moins 65 % de participation aux kills chacun. |

KDA = `stats.kda(kills, deaths, assists)` ((K + A) / D, D ≥ 1). `Stage.mission_key` : choisi
par l'organisateur, ou `None` = **tirée au sort** au départ de l'étape (« l'enveloppe »), sans
répéter une mission déjà tirée dans le challenge tant que c'est possible ; le tirage est
enregistré sur l'étape (`mission_key`) au moment de l'annonce de départ (ou au premier calcul
après `starts_at`).

## 4. Monuments (`app/services/monuments.py`)

Une quête = `key`, `title`, `rule` (FR), paramètres réglables (`Stage.monument_params`, JSON,
défauts ci-dessous), un évaluateur sur les **parties comptées de l'étape** du duo, dans l'ordre
de fin, qui renvoie `done`, `done_at` (fin de la partie qui valide), `progress`
(`{"value": x, "target": y, "label": "Série 2/3"}`) pour l'affichage.

| key | ville par défaut | titre | règle | paramètres |
|---|---|---|---|---|
| `jet` | Genève · Jet d'eau | Le Jet qui ne retombe pas | L'un de vous enchaîne 3 victoires d'affilée avec un KDA ≥ 4 à chaque fois ; une défaite ou un KDA plus bas et le jet retombe à zéro. Compteur par joueur, sur les parties comptées. | `streak`=3, `kda`=4 |
| `miracle` | Lyon · Basilique de Fourvière | Le Miracle de Fourvière | L'un de vous gagne sans mourir avec au moins 20 kills + assists. | `ka`=20 |
| `piliers` | Paris · Tour Eiffel | Les 4 piliers de la Dame de fer | L'un de vous gagne avec un quadrakill ou un pentakill (`largest_multi_kill` ≥ 4 ou `quadra_kills + penta_kills` ≥ 1), ou avec au moins 33 assists. | `assists`=33 |
| `spheres` | Bruxelles · Atomium | Les 9 sphères de l'Atomium | Gagnez avec au moins 9 kills + assists chacun et 1 mort maximum à vous deux. | `ka`=9, `deaths`=1 |
| `chefs` | Amsterdam · Rijksmuseum | Les chefs-d'œuvre du Rijksmuseum | L'un de vous signe 3 victoires avec un KDA ≥ 8, chacune avec un champion différent. | `count`=3, `kda`=8 |

Progression affichée : `jet` = meilleure série en cours du duo (« Série 2/3 ») ; `miracle` =
meilleure victoire sans mort (« 14/20 K+A sans mourir ») ; `piliers` = meilleur des deux (« 21/33
assists » ou « Quadrakill ! ») ; `spheres` = meilleure victoire (« 7/9 · 10/9 · 2 morts ») ;
`chefs` = chefs-d'œuvre du meilleur joueur (« 2/3 : Ahri, Lux »). Un monument conquis par un
autre duo est « raté » pour les autres.

## 5. Étapes (`Stage`) et villes

`Stage` : `id`, `number` (1..N, unique), `city`, `landmark`, `starts_at`, `ends_at` (UTC,
nullable tant que non planifiées), `mission_key` (nullable), `monument_key`, `monument_params`
(JSON texte, nullable = défauts), `start_announced_at`, `end_announced_at`,
`monument_announced_at` (nullable), `created_at`. Étapes par défaut (sans dates) :
Genève/Jet d'eau/`jet`, Lyon/Basilique de Fourvière/`miracle`, Paris/Tour Eiffel/`piliers`,
Bruxelles/Atomium/`spheres`, Amsterdam/Rijksmuseum/`chefs`. Coordonnées connues des villes pour la
carte (`app/services/race.py: CITY_COORDS`, lat/lon) : Genève, Lyon, Paris, Bruxelles, Amsterdam,
Londres, Lausanne, Zurich, Annecy, Marseille, Milan, Turin, Barcelone, Berlin, Rome, Munich,
Strasbourg, Bordeaux, Lille, Nice ; ville inconnue → placée sur un tracé schématique.

Génération : `POST /api/admin/race/stages/generate {first_date: "AAAA-MM-JJ", start: "18:00",
end: "00:00", count: 5}` crée/replace N étapes consécutives (un soir par jour ; `end` ≤ `start`
= le lendemain), en gardant villes/monuments/missions existants par numéro.

## 6. API

Public :
- `GET /api/race` → `{format, status, points: {places: [...], mission, monument},
  current_stage, next_stage, stages: [StageView], standings: [Standing], generated_at}`.
  - `StageView` = `{number, city, landmark, lat, lon, starts_at, ends_at, status:
    "unplanned"|"upcoming"|"live"|"provisional"|"final", mission: {key, title, description,
    points, drawn} | null (null tant qu'une mission tirée au sort n'est pas révélée),
    monument: {key, title, rule, points, conquered: [{team_id, name, color, at, detail}],
    progress: {team_id: {done, label, value, target}}}, results: [{position|null, team_id,
    name, color, lp, lp_pending, games, wins, over_quota, place_points, mission_done,
    mission_points, monument_points, points, played}]}`.
  - `Standing` = `{position, team_id, name, color, players: [{player_id, display_name,
    icon_url}], points, stages_won, lp, per_stage: [points|null], provisional}`.
- `GET /api/race/teams/{team_id}` → vue d'un duo pour l'étape en cours (servira à l'application
  compagnon) : `{team, stage, position, points, mission: {..., done}, monument: {..., progress,
  conquered_by_other}, remaining_games}`.

Admin (`require_admin`) :
- `GET /api/admin/race` → config : `{format, stage_points, mission_points, monument_points,
  games_per_day, duo_rank_check, stages: [stage complète + monument_params effectifs],
  missions: catalogue, monuments: catalogue}`.
- `PATCH /api/admin/race` → met à jour `format`, `stage_points`, `mission_points`,
  `monument_points`, `duo_rank_check`.
- `POST /api/admin/race/stages/generate` (ci-dessus), `PATCH /api/admin/race/stages/{number}`
  (`city`, `landmark`, `starts_at`, `ends_at`, `mission_key` (ou `null` = tirage),
  `monument_key`, `monument_params`), `POST /api/admin/race/stages` (ajoute une étape),
  `DELETE /api/admin/race/stages/{number}` (renumérote).

Caisses de fiches malus (`app/api/routes_crates.py`, détail au § 11) :

| Méthode | Chemin | Corps | Réponse et codes |
|---|---|---|---|
| GET | `/api/crates` | – | vue publique (200), sans mot de passe |
| GET | `/api/crates/{crate_id}` | – | vue complète d'une caisse ouverte (tapis compris) ; 404 « Caisse introuvable. » si inconnue ou scellée |
| GET | `/api/admin/crates` | – | vue organisateur (étapes qui distribuent, duos qui ont joué, lanterne rouge et monument proposés, blocages, avertissements) |
| POST | `/api/admin/crates/prepare` | `{stage_number, last_team_id?, monument_team_ids?}` | `{round, public}` ; 400, 404, 409 |
| POST | `/api/admin/crates/open` | `{crate_id?}` (caisse attendue) | caisse ouverte, tournée, main, légendaires ; 409 si déjà ouverte ou rien à ouvrir ; 400 hors course |
| PATCH | `/api/admin/crates/{crate_id}` | `{status: in_hand\|played\|discarded, target_team_id?, played_stage?}` | `{crate, public}` ; 404, 409, 400, 422 |
| POST | `/api/admin/crates/cancel` | `{stage_number}` | `{stage_number, dropped, public}` ; 409 |
| POST | `/api/admin/crates/trial` | `{kind?}` (`voyage` par défaut, `revanche`, `monument`) | caisse d'essai `{trial: true, crate, now}` (tapis compris, sans duo ni numéro ; `starts_at` départ commun, `ends_at` fin du maintien), rien d'écrit ; 409 pendant une tournée, tant que l'essai précédent passe (jusqu'à son `ends_at`, ≈ 20 s) ou que la révélation d'une caisse qui vient de s'ouvrir n'est pas finie (message avec le temps restant) ; 400 hors course, course finie ou sorte inconnue |

`last_team_id` absent : la lanterne rouge du site ; présent et `null` : pas de lanterne rouge.
`monument_team_ids` absent : les conquérants du site. Événements : `crates_ready` `{stage_number,
city, total, added, next}`, `crate_opened` (la réponse de l'ouverture, tapis compris),
`crate_updated` `{id, team_id, status}`, `crates_cancelled` `{stage_number, dropped}`,
`crate_trial` (la réponse de la caisse d'essai : jouée par les pages `/caisse` seulement, toutes au
départ commun `starts_at`, jamais rejouée à l'arrivée d'un écran ni une fois son tapis arrêté) ; la
réinitialisation passe par `challenge_reset`.

## 7. Intégration aux stats existantes (format `race`)

`app.api.leaderboard.build_leaderboard` (et `compute_single_player_stats`) : en format `race`,
les participations passées à `compute_player_stats` sont **uniquement les parties comptées**
(en duo, dans une étape, dans le quota), avec la fenêtre de l'édition (`start_at`/`end_at` du
challenge, pour le rang de départ), quota désactivé, puis `lp_net` du joueur = somme de ses
`counted_lp` sur ces parties.

**Membres d'un duo** : une partie compte quand deux membres du duo (actifs ou non) l'ont jouée
ensemble. Course partie, désactiver un joueur le laisse rattaché à son duo (`former_ids` dans
`TeamPublic`) : ses parties passées restent comptées, et un remplaçant peut le rejoindre (trois
membres, deux actifs). Avant le départ, désactiver retire le joueur de son duo (comportement v1).
Course partie, supprimer un duo est refusé ; course terminée, les étapes et le format sont figés. Les duos sont classés par
**points** (`TeamStats.race_points`, `race_stages_won`, `race_lp`, `position` = place au
général). Les pages existantes (Classement, Duos, fiche joueur, Rangs, Palmarès) continuent de
marcher sur ces données. Le palmarès en format `race` : podium par points, plus `stages`
(vainqueur de chaque étape) et `monuments` (conquérant ou invaincu) dans le payload.

## 8. Discord (format `race`)

- **Départ d'étape** (à `starts_at`, une fois, rattrapage jusqu'à 3 h après) : ville, horaire,
  mission (révélée/tirée à ce moment), monument et sa quête, rappel du barème. Rôle mentionné.
- **Monument conquis** (dès que détecté, une fois) : duo, ville, détail de la partie
  (champion, score), +10.
- **Arrivée d'étape** (à `ends_at + 30 min`, une fois) : podium de l'étape avec points, missions
  réussies, monument (conquérant ou invaincu), classement général, prochaine ville.
- Caisses : un récapitulatif par tournée (30 s après la dernière ouverture, le temps des animations ;
  sans mention du rôle),
  les légendaires mises en avant (le nom de chaque fiche tirée, au pluriel s'il y en a plusieurs),
  puis les épiques.
- L'annonce v1 « c'est parti » n'est pas envoyée en format `race` (le départ de l'étape 1 la
  remplace). Cartes de résultat par partie : inchangées.

## 9. La roue des duos (`app/services/wheel.py`, page `/roue`)

- **Choix** : l'organisateur saisit pour chaque joueur actif **1 ban** et **1 préférence**
  (table `DraftChoice` : `player_id` unique, `ban_player_id`, `pref_player_id`). Ban ≠ soi ;
  préférence ≠ soi et ≠ ban.
- **Règles** : un ban n'interdit rien, c'est un poids. Seule contrainte : si `duo_rank_check`
  (défaut vrai), deux joueurs dont les tiers Solo/Duo actuels sont à plus de
  `Settings.duo_max_tier_gap` (défaut 1) tiers d'écart ne peuvent pas être ensemble (Master,
  Grand Maître et Challenger comptent comme un tier au-dessus de Diamant ; un joueur sans rang
  est compatible avec tout le monde). Poids d'un duo : base 1 ; préférence d'un seul côté × 1,3,
  réciproque × 1,6 (« petit bonus ») ; ban d'un seul côté × 0,25 (`WEIGHT_BAN_ONE_WAY`),
  réciproque × 0,1 (`WEIGHT_BAN_MUTUAL`) ; les deux se multiplient (A bannit B qui veut A :
  1,3 × 0,25).
- **Secret** : la roue publique montre chaque partenaire possible avec une **part égale**
  (`share` = 1/n) ; les vrais poids ne servent qu'au tirage côté serveur (`weighted_pick`) et ne
  sont ni envoyés ni enregistrés (`WheelState.spins` ne garde que les ids des partenaires). La
  liste des partenaires d'un tour ne dépend que des joueurs restants et de l'écart de rang : à
  tirages identiques, `GET /api/wheel` et les événements `wheel_started` / `wheel_spin` sont
  identiques avec ou sans bans et préférences (testé). `weights` (public) liste les facteurs de la
  règle, jamais qui a choisi qui.
- **Jamais de blocage** : avant le tirage, il doit exister au moins une répartition complète
  valide (sinon erreur claire : quels joueurs n'ont plus de partenaire possible à cause de l'écart
  de rang ; les bans ne bloquent jamais). À chaque tour, la roue ne montre que les partenaires qui
  laissent une répartition complète possible pour les joueurs restants (couplage parfait,
  recherche exacte avec mémo sur bitmask).
- **Effet de bout en bout** (calcul exact sur le vrai code, vérifié par 200 000 tirages par cas,
  sans contrôle des rangs, autres joueurs sans choix) : chances que A et B finissent ensemble.

  | Cas | 8 joueurs | 10 joueurs | 12 joueurs |
  |---|---|---|---|
  | Aucun choix entre eux | 14,3 % | 11,1 % | 9,1 % |
  | Ban d'un seul côté | 6,8 % (÷ 2,1) | 4,8 % (÷ 2,3) | 3,7 % (÷ 2,5) |
  | Ban réciproque | 4,9 % (÷ 2,9) | 3,3 % (÷ 3,4) | 2,4 % (÷ 3,8) |
  | Préférence d'un seul côté | 16,6 % (× 1,16) | 13,1 % (× 1,18) | 10,9 % (× 1,2) |
  | Préférence réciproque | 18,7 % (× 1,31) | 15,0 % (× 1,35) | 12,5 % (× 1,38) |
  | A bannit B, B veut A | 7,7 % (÷ 1,9) | 5,6 % (÷ 2) | 4,3 % (÷ 2,1) |

  Un ban pèse moins que son × 0,25 de bout en bout : les derniers tours offrent peu de choix (le
  dernier est forcé). Le tour de chaque joueur arrive dans un ordre aléatoire, donc le joueur qui
  tourne est uniforme parmi les restants : le calcul exact est une récurrence sur les ensembles de
  joueurs restants.
- **Déroulé** (état `WheelState` en base, une seule ligne) : `start` (fige joueurs, choix,
  ordre de passage aléatoire), `spin` (le prochain joueur non apparié tourne : tirage pondéré
  côté serveur, paire enregistrée), `finish` (crée les duos comme `perform_draw`, statut `drawn`,
  Discord), `cancel`. Chaque spin publie `wheel_spin`
  `{index, chooser, options: [{player_id, display_name, icon_url, share}], partner_id, pairs}`
  (parts égales) ; la page `/roue` (publique) anime la roue (parts égales) et atterrit dans la part
  du partenaire tiré ; les spectateurs voient la même chose (événements).
- **Révélation** (après `finish`, sur `/roue` et sur Discord ; rien avant) : les préférences
  (`reveal.entries`) : 💞 réciproque et réunis, 💘 exaucée, 💔 râteau (avec qui il a finalement
  atterri), 🙃 triangle (A choisit B qui choisit C) ; puis les bans (`reveal.bans`, une ligne par
  ban, une seule s'il est réciproque) : 😈 ban que la roue n'a pas respecté (ils sont en duo),
  ⚔️ ban réciproque respecté, 🚫 ban respecté. `summary` : `bans` (nombre de bans) et `braved`.
- **Organisateur** : le volet « Bans et préférences » (fermé au chargement, sur `/roue` comme sur
  l'accueil) ne charge `GET /api/admin/draft` qu'ouvert et vide le tableau dès qu'il se referme ;
  volet fermé, la page ne lit que `GET /api/admin/wheel/status` (lancement possible ? aucun choix
  dedans). Dans le volet, après la roue ou un tirage instantané : « 🎲 Ban bravé : X et Y sont
  ensemble (X avait banni Y) » pour chaque duo formé malgré un ban (`draft_view.bans_braved`,
  jamais public).
- API : `GET /api/wheel` (public, parts égales, sans bans ni préférences avant la fin), `GET
  /api/admin/draft`, `GET /api/admin/wheel/status`, `PUT /api/admin/draft/{player_id}
  {ban_player_id, pref_player_id}`, `POST /api/admin/wheel/start|spin|finish|cancel`.
  `POST /api/admin/draw` (tirage instantané) applique les mêmes règles sans animation.
- La réinitialisation efface `DraftChoice` et `WheelState`.

## 10. Pages

- **Classement** (`/dashboard`) en format `race` : en haut la course — carte de la route
  (villes, tracé fait/à venir, étape en cours qui pulse, vainqueur sous chaque ville), carte de
  l'étape en cours ou à venir (compte à rebours, mission, monument + progression des duos,
  classement d'étape en direct avec points), classement général par points (une colonne par
  ville) ; puis les cartes de duos et la table des joueurs existantes.
- **Accueil** (`/`) en format `race` : page de présentation de l'édition (hero « La course de … à … »,
  chiffres clés, sommaire collant, bandeau de l'étape, principe, route, déroulé d'une étape, points,
  monuments, missions, fiches malus, l'essentiel, coureurs, roue des duos intégrée via
  `_roue_board.html` avec `roue_embed`, palmarès). L'ordre des sections suit `data-status`
  (inscriptions, roue en cours, duos formés, course, fin). Rendus partagés avec `/regles` dans
  `static/js/race-sections.js` ; styles dans `static/css/presentation.css` ; mode présentation
  (touche P ou `?presentation=1`). Le format classique garde l'accueil d'origine.
- **Règles** (`/regles`) : page de présentation (règle en une phrase, déroulé d'une étape,
  barème, monuments, ce qui compte), alimentée par `/api/race` (villes, dates, quêtes, points).
- **Roue** (`/roue`) : la roue animée (parts égales), les duos formés, la révélation ; panneau
  organisateur (Démarrer/Tourner/Valider/Annuler, saisie des bans/préférences dans un volet secret
  fermé par défaut) visible avec le mot de passe Admin.
- **Caisse** (`/caisse`) : la caisse Fret Express. Ouverture en direct (tapis animé, organisateur
  aux commandes comme la roue), caisses de l'étape, mains publiques, chances, journal avec
  « Revoir ». Démo dans la section malus de l'accueil et de `/regles`. Hors tournée,
  l'organisateur a « 🧪 Caisse d'essai » (sorte au choix) : tous les écrans de `/caisse` jouent
  ensemble le même essai, marqué « ESSAI », sans rien garder (§ 11, Caisses).
- **Admin** : section « Course » (format, barème, points mission/monument, parties par duo et
  par étape, contrôle des rangs, génération et édition des étapes) ; liens vers `/roue` et `/caisse`.
- **Palmarès** : en format `race`, podium par points, vainqueurs d'étape et monuments conquis.
- Barre de navigation : « Règles », « Roue » et « Caisse » ajoutés.

## 11. Fiches malus (catalogue `app/services/malus.py`)

Un duo gagne ses fiches en ouvrant des **caisses** à l'arrivée des étapes (toutes sauf la
dernière ; fiches jouées à partir de l'étape 2) et les joue sur un **autre** duo avant le départ
suivant. Le site tire les caisses en direct (`app/services/crates.py`, page `/caisse`, tapis animé,
organisateur aux commandes comme pour la roue) et tient les mains, qui sont publiques. Le moteur des
effets (riposte, contrôle automatique) n'existe pas encore : l'organisateur annonce et contrôle les
fiches jouées avec les données du site, et publie le classement d'étape corrigé, qui désigne aussi
la lanterne rouge et le conquérant du monument. Le catalogue (textes, règles, `check_rule` pour le
contrôle exact, chances des caisses) est affiché sur l'accueil et `/regles` par
`static/js/race-sections.js`.

Principes : jouer autrement plutôt que jouer moins (une seule fiche retire une partie, aucune ne
retire de temps de jeu, hors esquive choisie par le duo) ; jamais de sabotage (les 3 coéquipiers sont des inconnus : rôle ou champion
imposé, on joue pour gagner) ; une seule sanction, la **partie blanche** ; une donnée absente profite
au duo visé.

| key | rareté | sorte | en bref |
|---|---|---|---|
| `visa_refuse` | commune | malus | un rôle interdit aux deux joueurs (rôle réellement joué, `position`) |
| `valise_perdue` | commune | malus | un champion déjà joué en Solo/Duo confisqué à chaque joueur |
| `globe_trotter` | commune | malus | un même champion dans 2 parties comptées au plus, par joueur |
| `peage` | commune | malus | 1 balise de contrôle par tranche de 10 min de jeu, chacun |
| `enveloppe_piegee` | commune | malus | la mission du soir à réussir dans 2 parties |
| `carte_postale` | commune | malus | une carte postale sur Discord après chaque défaite (sur l'honneur) |
| `sac_a_dos_leste` | commune | malus | 1 partie comptée de moins (quota − 1, ne pèse qu'au quota) |
| `amulette` | commune | protection | annule un malus commun, rare ou épique (jamais une légendaire) |
| `place_reservee` | rare | malus | un rôle que l'un des deux doit jouer à chaque partie |
| `auto_stop` | rare | malus | les LP de la 1re victoire (30 au plus) passent au lanceur |
| `retour_a_l_envoyeur` | rare | protection | renvoie un malus commun, rare ou épique au lanceur |
| `depaysement` | *épique* | malus | chaque joueur perd son rôle de prédilection (le plus joué dans ses parties comptées de la course avant le départ ; égalité : au choix du lanceur ; sans partie : rien) pour l'étape (`position`) |
| `siege_attribue` | *épique* | malus | un joueur nommé par le lanceur joue le rôle attribué dans chaque partie comptée de l'étape (`position`) |
| `assurance_tous_risques` | *épique* | protection | annule n'importe quel malus, légendaire comprise (la seule parade contre elles) |
| `voyage_organise` | **légendaire** | malus | le lanceur choisit le champion d'un joueur visé pour la 1re partie comptée commencée après le départ (3 champions dans l'ordre ; bans et champions des 8 joueurs hors du duo lus dans `Match.raw_json`) |
| `lune_de_miel` | **légendaire** | malus | le lanceur choisit le champion des deux joueurs pour une partie (3 champions dans l'ordre pour chacun, aucun sur les deux listes ; les règles de Voyage organisé pour chaque joueur) |
| `circuit_impose` | **légendaire** | malus | le lanceur impose un rôle à chaque joueur (deux rôles différents) pour les 2 premières parties comptées commencées après le départ (`position`) |

17 fiches : 8 communes, 3 rares, 3 épiques, 3 légendaires (14 malus, 3 protections ; 13 malus sur
14 vérifiables avec les stats). Les épiques sont des malus de rôle d'une étape entière, plus durs
que Visa refusé et Place réservée, et la seule parade contre une légendaire. Une légendaire peut
sortir de n'importe quelle caisse, pour n'importe quel duo (une par duo toutes confondues, 3 au
plus, au moins une par course : règles de la rareté, la fiche est ensuite l'une des trois au
hasard), se joue en plus du malus de l'étape, avec les mêmes limites qu'un malus (jamais sur la
cible de son autre malus) et n'est arrêtée que par l'Assurance tous risques (l'Amulette et Retour
à l'envoyeur s'arrêtent à l'épique). Leurs cas limites (`LEGENDARY_GUIDE`, « Les légendaires, le
mode d'emploi ») sont affichés repliés sous les fiches : tout Voyage organisé, qui vaut pour chaque
joueur sous Lune de miel, puis ce qui est propre à Lune de miel et à Circuit imposé (rôles en
conflit avec un autre malus refusés 40 min avant le départ). Le futur moteur devra stocker les
joueurs visés, les listes ordonnées définitives (rayures et remplaçants compris) ou les rôles
imposés, annoncés 30 min avant le départ.

### Caisses (`app/services/crates.py`, page `/caisse`)

Trois sortes (`malus.CRATE_KINDS`, source unique des chances et des textes) :

| sorte | qui l'ouvre | commune | rare | épique | légendaire |
|---|---|---|---|---|---|
| 📦 caisse de voyage (`voyage`) | chaque duo qui a joué l'étape (au moins une partie comptée) | 60 % | 24 % | 10 % | 6 % |
| 🏮 caisse de la revanche (`revanche`) | la lanterne rouge (dernier de l'étape parmi ceux qui ont joué), à la place de sa caisse de voyage | 40 % | 32 % | 16 % | 12 % |
| 🏛️ caisse du monument (`monument`) | chaque conquérant du monument, en plus de sa caisse | 0 % | 70 % | 18 % | 12 % |

Toutes les arrivées distribuent, sauf la dernière. Un duo qui n'a pas joué l'étape ne reçoit rien.

- **Tirage** (côté serveur, `random.SystemRandom`) : la rareté selon les chances de la caisse, puis
  une fiche au hasard dans cette rareté, chacune avec la même chance. Doublons permis, sauf une
  deuxième légendaire pour un même duo (deux duos peuvent tirer la même). Sans quota (`games_per_day` à 0), Sac à dos lesté est retiré des caisses, sans
  changer les chances des raretés. Le tapis (64 tuiles, la gagnante à l'indice 56, arrêt décalé
  de ±0,38 tuile) est tiré en même temps et figé en base : tous les écrans et « Revoir » montrent
  le même.
- **Légendaires** (règles de la rareté, pas d'une fiche) : une par duo, toutes confondues (même
  jouée ou défaussée : la part légendaire de ses caisses suivantes passe aux épiques, `rule` =
  `une_par_duo`) ; 3 au plus sur la course (ensuite leur part passe aux épiques partout,
  `plafond`) ; au moins une par course (si aucune n'est sortie, la toute dernière caisse de la
  dernière tournée en donne une, `garantie`, chances 0/0/0/100). Aucun contrôle de classement : le
  1er du général peut en tirer une et la jouer. Les épiques n'ont ni plafond ni limite par duo.
- **Révélation** : maintien de 4 s (`hold_ms`), 5 s pour une épique (`epic_hold_ms`), 6 s pour une
  légendaire (`legendary_hold_ms`) ; `malus.CRATE_TIMING_MS`, exposé dans `crates.timing` du
  catalogue et de `GET /api/crates` (`rules.timing`), sert aussi à `crates.hold_ms` (fin d'un essai,
  attente après une vraie ouverture).
- **Tournée** : une fois l'étape définitive, l'organisateur vérifie la lanterne rouge et les
  conquérants du monument proposés par le site (il peut les corriger d'après son classement
  d'étape corrigé), puis « Préparer les caisses » : les caisses dues sont scellées dans un ordre
  d'ouverture tiré au sort. La préparation est idempotente (`due_key`) et se refait après une
  correction (seules les caisses manquantes sont ajoutées). Une seule tournée à la fois. « Ouvrir
  la caisse suivante » les ouvre une par une, dans l'ordre (garde contre le double clic et les
  deux onglets). Une caisse ouverte est acquise : jamais de nouveau tirage. « Annuler » retire les
  caisses encore scellées de l'étape. Les mains sont publiques ; l'organisateur tient le registre
  (en main, jouée, défaussée) et les effets se contrôlent à la main. La réinitialisation efface
  les caisses.
- **Caisse d'essai** (`crates.open_trial`, `POST /api/admin/crates/trial`, organisateur) : pour
  tester le déroulé avant la fin de l'étape 1, ou à tout moment de la course sauf une fois finie.
  Le serveur tire la fiche avec les chances **de base** de la sorte choisie (ni « une par duo », ni
  plafond, ni garantie ; Sac à dos lesté retiré sans quota) et construit le tapis comme pour une
  vraie caisse, puis publie `crate_trial` : toutes les pages `/caisse` ouvertes jouent le même tapis,
  arrêté sur la même fiche. **Horaire fixé par le serveur** : `starts_at` (départ commun,
  `TRIAL_LEAD_MS` = 2,5 s après le tirage, le temps qu'un relevé apporte l'essai aux autres pages) et
  `ends_at` (fin du maintien : tapis, maintien de la rareté, plus `TRIAL_EXTRA_HOLD_MS` = 4 s). Chaque
  page, organisateur compris, attend `starts_at` (caisse « ESSAI » et « Départ sur tous les écrans
  dans un instant… »), d'après l'horloge du serveur ; une page qui reçoit l'essai en retard entre dans
  l'intro ou le tapis au bon endroit (`play(crate, {elapsed})`), si bien que toutes s'arrêtent au même
  instant ; la révélation reste jusqu'à `ends_at` partout (mouvement réduit compris), puis retour à
  l'attente. **Rien n'est écrit** : ni caisse, ni main, ni journal, ni numéro, ni compteur de
  légendaires, ni Discord ; `public_view` et `admin_view` ne bougent pas. À l'écran : mode « Essai »,
  « ESSAI » sur la caisse, bandeau « Caisse d'essai · ne compte pas », aucun duo, verdict « Essai ·
  rien n'est gagné ». Pas d'essai fantôme : un écran ouvert après coup ne le voit pas (le premier
  relevé des événements ne rejoue rien) et un essai reçu après l'arrêt de son tapis (reconnexion,
  onglet en veille) est ignoré. Une seule chose à la fois sur les écrans, refus 409 sinon : pendant
  une tournée (caisses scellées : l'organisateur ouvre ou annule d'abord ses caisses), tant que la
  révélation d'une caisse qui vient de s'ouvrir n'est pas finie (`opened_at` + tapis + maintien :
  un essai n'écourte jamais la dernière vraie révélation ; dans la file d'une page, un essai attend
  toujours le maintien entier) et tant que l'essai précédent passe (jusqu'à son `ends_at` : double
  clic, PC et téléphone). Le bouton suit le même horaire (heure du serveur), donc il ne revient
  jamais pour un 409, et le message du 409 donne le temps restant.
- **Modèle `MalusCrate`** : `id`, `due_key` (unique, « s2:t5:base » ou « s2:t5:monument »),
  `stage_number`, `seq` (rang d'ouverture), `team_id` (clé étrangère `team.id`), `kind`
  (`voyage`|`revanche`|`monument`), `reason` (`played`|`last`|`monument`), `status`
  (`sealed` → `in_hand` ⇄ `played` ⇄ `discarded`), `number` (n° d'ouverture dans la course,
  unique), `rarity`, `card_key`, `rule` (`null`|`une_par_duo`|`plafond`|`garantie`), `odds` (JSON,
  chances appliquées), `reel` (JSON, les clés du tapis), `win_index`, `stop_offset`,
  `target_team_id`, `played_stage`, `created_at`, `opened_at`, `resolved_at`, `announced_at`.
- **Ordres de grandeur** (6 duos qui jouent tout, 5 étapes, donc 4 arrivées qui distribuent ;
  m monuments conquis aux étapes 1 à 4, de 0 à 4) : 24 caisses de base (20 de voyage, 4 de la
  revanche), plus m du monument, soit 24 à 28 fiches (environ 4 à 4,7 par duo, pour 4 malus
  jouables au plus ; l'ancien système en distribuait environ 14). Avec les règles retenues
  (simulation, 300 000 courses) : 1,64 à 1,88 légendaire en moyenne (jamais 0, jamais 4 ; 1 dans
  40 à 53 % des courses, 3 dans 17 à 27 %), la garantie sert dans 11 à 19 % des courses ; 2,8 à
  3,7 épiques par course (aucune dans 2 à 5 % des courses ; 3 à 5 caisses par course voient leur
  part légendaire fermée et passée aux épiques), environ 13,5 communes et 6,0 à 8,8 rares. Un duo
  a 27 à 31 % de chances de tirer une légendaire sur la course (chacune des trois à parts égales)
  et 40 à 48 % de tirer au moins une épique ; 73 à 78 % des légendaires vont à un duo qui n'est
  pas lanterne rouge au moment du tirage. Plus la rareté est haute, moins chaque fiche est
  probable, dans toutes les caisses (caisse de voyage : 7,5 % par commune, 8,57 % sans Sac à dos
  lesté, 8 % par rare, 3,33 % par épique, 2 % par légendaire ; caisse de la revanche : 10,67 % par
  rare, 5,33 % par épique, 4 % par légendaire ; caisse du monument : 23,33 % par rare, 6 % par
  épique, 4 % par légendaire).
