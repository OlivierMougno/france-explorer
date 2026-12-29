# Données géographiques

Chaque critère possède ses dossiers de données source et de traitement.

- altitude/processed/ contient le raster national et son COG dérivé.
- railways/raw/ conserve le GeoJSON SNCF d’origine.
- railways/processed/ contient les points de gares voyageurs dédupliqués, le rapport de dispersion et les métadonnées de traitement.

Le champ SNCF voyageurs = O indique le référencement voyageurs dans ce jeu
de données; il ne constitue pas une confirmation de desserte commerciale
effective à la date d’utilisation.

- apl/raw/ conserve le fichier ODS Drees d’origine.
- apl/processed/apl_communes_2024.csv relie les communes du maillage aux
  indicateurs C (APL généralistes) et E (APL des médecins de 62 ans ou moins).
  Les arrondissements de Paris, Marseille et Lyon sont agrégés par moyenne
  pondérée avec la population standardisée de la colonne G. Les valeurs
  manquantes restent vides et sont exclues seulement lorsque le filtre APL est
  actif. apl/processed/metadata.json documente les contrôles, les exclusions et
  les moyennes pondérées ; unmatched_apl.csv liste les lignes non métropolitaines.

L’APL exprime des consultations/visites accessibles par habitant standardisé,
pas un pourcentage. Source : Drees, chiffres 2024.
