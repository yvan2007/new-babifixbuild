from decimal import Decimal, InvalidOperation

from django.db import models
from django.contrib.auth.models import User
from django.core.validators import MaxLengthValidator
from django.utils import timezone


class Provider(models.Model):
    """Aligné diagramme UML : Prestataire (validation, tarif, notes)."""

    class Status(models.TextChoices):
        PENDING = "En attente", "En attente"
        VALID = "Valide", "Valide"
        SUSPENDED = "Suspendu", "Suspendu"
        REFUSED = "Refuse", "Refuse"

    user = models.OneToOneField(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="provider_profile",
    )
    nom = models.CharField(max_length=120)
    specialite = models.CharField(max_length=80)
    ville = models.CharField(max_length=80)
    statut = models.CharField(
        max_length=20, choices=Status.choices, default=Status.PENDING
    )
    years_experience = models.PositiveSmallIntegerField(default=0)
    bio = models.TextField(blank=True, default="")
    latitude = models.FloatField(null=True, blank=True)
    longitude = models.FloatField(null=True, blank=True)
    # UML : tarifHoraire, noteMoyenne, nombreAvis, cniUrl, disponible
    tarif_horaire = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True
    )
    average_rating = models.FloatField(default=0.0)
    rating_count = models.PositiveIntegerField(default=0)
    disponible = models.BooleanField(default=True)
    cni_url = models.TextField(blank=True, default="")
    cni_recto_url = models.TextField(
        blank=True, default="", help_text="CNI face avant"
    )
    cni_verso_url = models.TextField(
        blank=True, default="", help_text="CNI face arrière"
    )
    selfie_url = models.TextField(
        blank=True,
        default="",
        help_text="Selfie avec CNI - validation identité",
    )
    video_intro_url = models.TextField(
        blank=True,
        default="",
        help_text="Vidéo intro 30-60s - filtre qualité",
    )
    photo_portrait_url = models.TextField(
        blank=True,
        default="",
        help_text="Photo de profil (URL) : visible après validation admin",
    )
    refusal_reason = models.TextField(
        blank=True,
        default="",
        help_text="Motif affiche au prestataire si dossier refuse",
    )
    # Score de fiabilité (Phase 4). Démarre à 100 (permissif). Baisse en cas
    # de no-show / annulation tardive, remonte à chaque prestation terminée.
    # Pour l'instant purement INDICATIF (aucun blocage) : le gating (visibilité,
    # quota, prépaiement) viendra dans un second temps.
    fiabilite_score = models.PositiveSmallIntegerField(
        default=100,
        help_text="Score de fiabilité 0-100 (indicatif). 100 = neutre/parfait.",
    )
    # Moteur KYC automatique : score 0-100 calculé à la soumission du dossier
    auto_check_score = models.IntegerField(
        default=0,
        help_text="Score de vérification automatique 0-100 (moteur KYC engine)",
    )
    auto_check_result = models.JSONField(
        default=dict,
        blank=True,
        help_text="Résultat détaillé du moteur KYC (checks, confiance, visages)",
    )
    auto_check_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Date/heure du dernier passage du moteur de vérification automatique",
    )
    category = models.ForeignKey(
        "Category",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="providers",
        help_text="Catégorie métier (icône / filtre client)",
    )
    is_approved = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Aligne sur statut Valide : visible apps client",
    )
    is_certified = models.BooleanField(
        default=False,
        help_text="Badge 'Prestataire Certifie' : validation apres review admin",
    )
    certified_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Date de certification Admin",
    )
    # M2: Premium abonnement
    is_premium = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Abonnement premium payant actif (silver/gold)",
    )
    premium_tier = models.CharField(
        max_length=20,
        blank=True,
        default="",
        choices=[
            ("standard", "Standard"),
            ("silver", "Silver"),
            ("gold", "Gold"),
        ],
    )
    premium_since = models.DateTimeField(
        null=True,
        blank=True,
    )
    premium_until = models.DateTimeField(
        null=True,
        blank=True,
    )
    is_premium_annual = models.BooleanField(
        default=False,
        help_text="Abonnement souscrit en formule annuelle (sinon mensuelle)",
    )
    premium_trial_used = models.BooleanField(
        default=False,
        help_text="L'essai gratuit premium (7 jours) a déjà été utilisé",
    )
    # v2 : Galerie réalisations (max 12 photos, data URL base64)
    portfolio_photos = models.JSONField(
        default=list,
        blank=True,
        help_text="Liste de {photo, caption, added_at} : max 12 entrées",
    )
    # v2 : Photos avant/après intervention
    before_photos = models.JSONField(
        default=list,
        blank=True,
        help_text="Liste photos avant intervention",
    )
    after_photos = models.JSONField(
        default=list,
        blank=True,
        help_text="Liste photos après intervention",
    )
    is_deleted = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Soft delete - prestataire supprime si True",
    )
    # Wallet prestataire
    solde_fcfa = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=0,
        help_text="Solde disponible pour retrait (FCFA)",
    )
    wallet_phone = models.CharField(
        max_length=20,
        blank=True,
        default="",
        help_text="Numéro Mobile Money pour les retraits (MTN/Orange/Wave)",
    )
    wallet_operator = models.CharField(
        max_length=20,
        blank=True,
        default="",
        choices=[
            ("mtn", "MTN Mobile Money"),
            ("orange", "Orange Money"),
            ("wave", "Wave"),
            ("moov", "Moov Money"),
        ],
        help_text="Opérateur Mobile Money préféré",
    )
    # Numéro de retrait secondaire (secours). Le solde reste unique ; le
    # prestataire peut retirer vers l'un ou l'autre numéro. Comme Wave
    # fonctionne sur presque tous les numéros CI, chaque numéro peut recevoir
    # via son opérateur natif OU via Wave (canal choisi au moment du retrait).
    wallet_phone_2 = models.CharField(
        max_length=20,
        blank=True,
        default="",
        help_text="2e numéro Mobile Money pour les retraits (secours)",
    )
    wallet_operator_2 = models.CharField(
        max_length=20,
        blank=True,
        default="",
        choices=[
            ("mtn", "MTN Mobile Money"),
            ("orange", "Orange Money"),
            ("wave", "Wave"),
            ("moov", "Moov Money"),
        ],
        help_text="Opérateur natif du 2e numéro",
    )
    # Dernier canal de retrait utilisé (numéro + opérateur) pour proposer un
    # défaut intelligent. N'écrase jamais les numéros enregistrés ci-dessus.
    wallet_last_phone = models.CharField(max_length=20, blank=True, default="")
    wallet_last_operator = models.CharField(max_length=20, blank=True, default="")
    # Signature numérique du contrat BABIFIX (serveur)
    contrat_accepte_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Horodatage de l'acceptation du contrat BABIFIX",
    )
    contrat_version = models.CharField(
        max_length=10,
        blank=True,
        default="",
        help_text="Version du contrat signé (ex: '1.0', '1.1')",
    )

    # KYC : Vérification identité prestataire
    kyc_status = models.CharField(
        max_length=20,
        choices=[
            ("not_submitted", "Non soumis"),
            ("pending", "En attente"),
            ("under_review", "En examen"),
            ("approved", "Approuvé"),
            ("rejected", "Rejeté"),
        ],
        default="not_submitted",
    )
    kyc_rejection_reason = models.TextField(
        blank=True,
        default="",
        help_text="Motif de rejet du dossier KYC",
    )
    kyc_cni_number = models.CharField(
        max_length=80,
        blank=True,
        default="",
        help_text="Numéro de la CNI",
    )
    kyc_cni_expiry = models.DateField(
        null=True,
        blank=True,
        help_text="Date d'expiration de la CNI",
    )
    kyc_cni_mrz = models.CharField(
        max_length=120,
        blank=True,
        default="",
        help_text="Zone MRZ TD1 (3 lignes ICAO 9303) au verso de la CNI ONECI si fournie",
    )
    kyc_image_hashes = models.JSONField(
        default=dict,
        blank=True,
        help_text="Empreintes SHA-256 et dHash perceptuelles des pieces KYC (anti-fraude inter-comptes)",
    )
    kyc_cni_recto_url = models.TextField(
        blank=True,
        default="",
        help_text="URL recto CNI (base64 ou fichier)",
    )
    kyc_cni_verso_url = models.TextField(
        blank=True,
        default="",
        help_text="URL verso CNI (base64 ou fichier)",
    )
    kyc_selfie_url = models.TextField(
        blank=True,
        default="",
        help_text="URL selfie avec CNI",
    )
    kyc_submitted_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Date/heure de soumission du dossier KYC",
    )
    kyc_reviewed_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Date/heure de validation/rejet par admin",
    )
    kyc_reviewed_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="kyc_reviews",
        help_text="Admin qui a examiné le dossier",
    )
    # Privacy-by-design : horodatage de purge des images d'identité (selfie +
    # CNI recto/verso). Une fois le dossier traité, on ne garde plus les images
    # brutes : seulement le résultat, le numéro masqué et la date d'expiration.
    kyc_documents_purged_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Date de suppression des images d'identité (minimisation des données).",
    )

    # Classification ivoirienne en 3 Paliers & Supervision terrain
    class ArtisanTier(models.TextChoices):
        PALIER_1 = "palier_1_proximite", "Palier 1 · Artisan de Proximite (Terrain / Autodidacte)"
        PALIER_2 = "palier_2_maitre", "Palier 2 · Maitre Artisan (Chambre des Metiers CNMCI)"
        PALIER_3 = "palier_3_entreprise", "Palier 3 · Entreprise / Societe BTP (RCCM)"

    artisan_tier = models.CharField(
        max_length=30,
        choices=ArtisanTier.choices,
        default=ArtisanTier.PALIER_1,
        help_text="Niveau d'accreditation de l'artisan selon la nomenclature ivoirienne",
    )
    commune_rattachement = models.CharField(
        max_length=80,
        blank=True,
        default="",
        help_text="Commune d'intervention principale (ex : Cocody, Yopougon, Abobo...)",
    )
    whatsapp_interview_requested = models.BooleanField(
        default=False,
        help_text="Entretien visio WhatsApp 5 min demande par l'artisan",
    )
    supervisor_notes = models.TextField(
        blank=True,
        default="",
        help_text="Notes d'evaluation du superviseur de zone",
    )
    supervisor_verified_by = models.CharField(
        max_length=120,
        blank=True,
        default="",
        help_text="Identite ou matricule du superviseur de zone validateur",
    )
    supervisor_verified_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Date/heure de validation par le superviseur de zone",
    )
    tools_check_passed = models.BooleanField(
        default=False,
        help_text="Controle de l'outillage professionnel valide",
    )
    # Palier 2 : Chambre Nationale des Metiers de Cote d'Ivoire (CNMCI)
    cnmci_number = models.CharField(
        max_length=60,
        blank=True,
        default="",
        help_text="Numero d'immatriculation CNMCI",
    )
    cnmci_card_url = models.TextField(
        blank=True,
        default="",
        help_text="Photo de la carte professionnelle CNMCI",
    )
    # Palier 3 : Entreprise BTP / PME (RCCM / DFE)
    rccm_number = models.CharField(
        max_length=80,
        blank=True,
        default="",
        help_text="Numero RCCM (Registre du Commerce et du Credit Mobilier)",
    )
    rccm_document_url = models.TextField(
        blank=True,
        default="",
        help_text="Document RCCM scanne",
    )
    compte_contribuable = models.CharField(
        max_length=60,
        blank=True,
        default="",
        help_text="Numero Compte Contribuable (DGI)",
    )
    dfe_document_url = models.TextField(
        blank=True,
        default="",
        help_text="Declaration Fiscale d'Existence (DFE)",
    )
    plafond_intervention_fcfa = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=100000,
        help_text="Plafond max par intervention (100 000 FCFA pour Palier 1, illimite pour Palier 3)",
    )
    # Regime SENSIBLE_CASIER (ex. Nounous, Garde d'enfants, Aide domicile, Chauffeurs)
    casier_judiciaire_url = models.TextField(
        blank=True,
        default="",
        help_text="Bulletin n°3 ou recepisse de casier judiciaire pour les metiers sensibles",
    )
    reference_contact_nom = models.CharField(
        max_length=120,
        blank=True,
        default="",
        help_text="Nom de la personne de reference (ancien employeur ou tuteur)",
    )
    reference_contact_tel = models.CharField(
        max_length=32,
        blank=True,
        default="",
        help_text="Telephone de la personne de reference",
    )
    certificat_medical_url = models.TextField(
        blank=True,
        default="",
        help_text="Certificat medical d'aptitude (optionnel)",
    )
    spec_answers = models.JSONField(
        default=dict,
        blank=True,
        help_text="Reponses specifiques liees au metier collectees a l'inscription",
    )
    metier_propose = models.ForeignKey(
        "MetierPropose",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="providers_en_attente",
        help_text="Metier propose par l'artisan lors de son inscription (Option A) avant creation de la categorie",
    )
    entretien_physique_valide = models.BooleanField(
        default=False,
        help_text="Entretien physique ou visio valide pour les metiers sensibles",
    )
    casier_date_emission = models.DateField(
        null=True,
        blank=True,
        help_text="Date d'emission du casier judiciaire (< 3 mois exige pour metiers sensibles)",
    )
    en_periode_probatoire = models.BooleanField(
        default=True,
        db_index=True,
        help_text="Periode probatoire active sur les 5 premieres missions terminees",
    )
    probation_missions_validees = models.PositiveSmallIntegerField(
        default=0,
        help_text="Nombre de missions validees en periode probatoire (seuil defaut 5)",
    )
    probation_controle_requis = models.BooleanField(
        default=False,
        help_text="Verification chantier aleatoire planifiee par l'admin pendant la probation",
    )
    is_task_force_b2b = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Recrutement interne exclusif Task Force B2B (jamais par inscription libre)",
    )
    task_force_convention_ref = models.CharField(
        max_length=80,
        blank=True,
        default="",
        help_text="Reference de la convention interne Task Force B2B",
    )
    task_force_convention_signed_at = models.DateTimeField(null=True, blank=True)
    bonus_reduction_fcfa = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=0,
        help_text="Bons de parrainage ou reduction non retirables utilisables sur l'app",
    )

    def save(self, *args, **kwargs):
        # is_approved doit TOUJOURS refléter statut=Valide. Avant ce correctif,
        # c'était synchronisé à la main dans chaque vue admin qui touche au
        # statut (accepter/refuser un prestataire, backfill…) : un seul point
        # oublié laisse un prestataire visible côté client sans être vraiment
        # approuvé, ou l'inverse. Calculé ici une fois pour toutes.
        self.is_approved = self.statut == Provider.Status.VALID
        update_fields = kwargs.get("update_fields")
        if update_fields is not None and "is_approved" not in update_fields:
            kwargs["update_fields"] = [*update_fields, "is_approved"]
        super().save(*args, **kwargs)

    def __str__(self):
        return self.nom

    # ── KYC : rétention & re-vérification ────────────────────────────────
    def purge_kyc_documents(self) -> bool:
        """Supprime les images d'identité brutes (selfie + CNI) tout en gardant
        la trace de vérification. Idempotent. Retourne True si une purge a eu lieu.

        Minimisation des données : une CNI/selfie n'a aucune raison d'être
        conservée indéfiniment une fois le dossier approuvé ou rejeté.
        """
        had_data = any([
            self.kyc_cni_recto_url,
            self.kyc_cni_verso_url,
            self.kyc_selfie_url,
            self.cni_url,
            self.cni_recto_url,
            self.cni_verso_url,
            self.selfie_url,
        ])
        if not had_data:
            return False
        self.kyc_cni_recto_url = ""
        self.kyc_cni_verso_url = ""
        self.kyc_selfie_url = ""
        self.cni_url = ""
        self.cni_recto_url = ""
        self.cni_verso_url = ""
        self.selfie_url = ""
        self.kyc_documents_purged_at = timezone.now()
        self.save(update_fields=[
            "kyc_cni_recto_url", "kyc_cni_verso_url", "kyc_selfie_url",
            "cni_url", "cni_recto_url", "cni_verso_url", "selfie_url",
            "kyc_documents_purged_at",
        ])
        return True

    def kyc_masked_cni(self) -> str:
        """Numéro de CNI masqué pour l'affichage admin (ex. 'CI•••••789')."""
        n = (self.kyc_cni_number or "").strip()
        if len(n) <= 4:
            return "•" * len(n)
        return n[:2] + "•" * (len(n) - 5) + n[-3:]

    def kyc_needs_reverification(self) -> bool:
        """True si le dossier est approuvé mais la CNI a expiré : il faut
        redemander une pièce valide au prestataire."""
        from datetime import date
        if self.kyc_status != "approved":
            return False
        if not self.kyc_cni_expiry:
            return False
        return self.kyc_cni_expiry < date.today()


class WalletTransaction(models.Model):
    """Historique des mouvements du wallet prestataire."""

    class TxType(models.TextChoices):
        CREDIT = "credit", "Crédit (paiement reçu)"
        DEBIT = "debit", "Débit (retrait)"
        COMMISSION = "commission", "Commission BABIFIX"
        REFUND = "refund", "Remboursement"

    class TxStatus(models.TextChoices):
        PENDING = "pending", "En attente"
        SUCCESS = "success", "Réussi"
        FAILED = "failed", "Échoué"

    provider = models.ForeignKey(
        Provider,
        on_delete=models.CASCADE,
        related_name="wallet_transactions",
    )
    tx_type = models.CharField(max_length=12, choices=TxType.choices)
    amount_fcfa = models.DecimalField(max_digits=12, decimal_places=2)
    status = models.CharField(max_length=10, choices=TxStatus.choices, default=TxStatus.SUCCESS)
    reference = models.CharField(max_length=100, blank=True, default="")
    description = models.TextField(blank=True, default="")
    operator = models.CharField(max_length=20, blank=True, default="")
    phone = models.CharField(max_length=20, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["provider", "-created_at"])]

    def __str__(self):
        return f"{self.tx_type} {self.amount_fcfa} FCFA · {self.provider_id}"


class Client(models.Model):
    nom = models.CharField(max_length=120)
    email = models.EmailField()
    ville = models.CharField(max_length=80)
    reservations = models.PositiveIntegerField(default=0)
    depense = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=0,
        help_text="Dépense totale en FCFA",
    )

    def depense_display(self):
        return f"{self.depense} francs CFA"

    def __str__(self):
        return self.nom


class Reservation(models.Model):
    """UML : Reservation + flux paiement espèces (déclaration client → confirmation prestataire → admin)."""

    class Status(models.TextChoices):
        # Anciens statuts (compatibilité)
        PENDING = "En attente", "En attente"
        CONFIRMED = "Confirmee", "Confirmee"
        IN_PROGRESS = "En cours", "En cours"
        WAITING_CLIENT = "En attente client", "En attente client"
        DONE = "Terminee", "Terminee"
        CANCELLED = "Annulee", "Annulee"

        # Nouveau parcours - demande et devis
        DEMANDE_ENVOYEE = "DEMANDE_ENVOYEE", "Demande envoyée"
        DEVIS_EN_COURS = "DEVIS_EN_COURS", "Devis en cours"
        # Visite de diagnostic/métré (optionnelle) : le presta doit se déplacer
        # pour chiffrer. Insérée AVANT le devis ; le devis direct reste possible.
        VISITE_DIAGNOSTIC = "VISITE_DIAGNOSTIC", "Visite de diagnostic"
        DEVIS_ENVOYE = "DEVIS_ENVOYE", "Devis envoyé"
        DEVIS_ACCEPTE = "DEVIS_ACCEPTE", "Devis accepté"
        INTERVENTION_EN_COURS = "INTERVENTION_EN_COURS", "Intervention en cours"

    class PaymentType(models.TextChoices):
        ESPECES = "ESPECES", "Especes"
        MOBILE_MONEY = "MOBILE_MONEY", "Mobile Money"
        CARTE = "CARTE", "Carte"
        AUTRE = "AUTRE", "Autre"

    class MobileMoneyOperator(models.TextChoices):
        """Operateurs courants en Cote d'Ivoire (Mobile Money)."""

        UNSPECIFIED = "", "Non precise"
        ORANGE_MONEY = "ORANGE_MONEY", "Orange Money"
        MTN_MOMO = "MTN_MOMO", "MTN Mobile Money"
        WAVE = "WAVE", "Wave"
        MOOV = "MOOV", "Moov Money"

    class CashFlowStatus(models.TextChoices):
        NA = "", "N/A"
        PENDING_PRESTATAIRE = "pending_prestataire", "En attente prestataire"
        PENDING_ADMIN = "pending_admin", "En attente validation admin"
        VALIDATED = "validated", "Valide"
        REFUSED = "refused", "Refuse"

    reference = models.CharField(max_length=40, unique=True)
    title = models.CharField(max_length=200, blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    client = models.CharField(max_length=120)
    prestataire = models.CharField(max_length=120)
    montant = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        help_text="Montant de la réservation en francs CFA",
    )
    statut = models.CharField(
        max_length=30, choices=Status.choices, default=Status.DEMANDE_ENVOYEE
    )
    latitude = models.FloatField(null=True, blank=True)
    longitude = models.FloatField(null=True, blank=True)
    # `address_label` reste le résumé compact « Rue, Quartier, Ville »
    # affiché par défaut ; les 5 champs ci-dessous permettent un affichage
    # structuré et pro côté prestataire (chacun avec son icône).
    address_label = models.CharField(max_length=500, blank=True, default="")
    address_street = models.CharField(max_length=200, blank=True, default="")
    address_quartier = models.CharField(max_length=120, blank=True, default="")
    address_ville = models.CharField(max_length=120, blank=True, default="")
    address_pays = models.CharField(max_length=80, blank=True, default="Côte d'Ivoire")
    # Repère textuel saisi librement par le client (« à côté de la pharmacie
    # XYZ », « en face de l'école Sainte-Marie », etc.) : pas géocodable.
    address_repere = models.CharField(max_length=300, blank=True, default="")
    # L'adresse affichee au prestataire est-elle encore approximative ?
    # True tant que le prestataire n'a pas accepte la demande : on masque
    # les details fins (rue, repere) pour proteger la vie privee du client.
    address_is_approximate = models.BooleanField(default=True)
    location_captured_at = models.DateTimeField(null=True, blank=True)
    payment_type = models.CharField(
        max_length=24,
        choices=PaymentType.choices,
        default=PaymentType.ESPECES,
    )
    mobile_money_operator = models.CharField(
        max_length=24,
        choices=MobileMoneyOperator.choices,
        default=MobileMoneyOperator.UNSPECIFIED,
        blank=True,
        help_text="Si paiement Mobile Money : Orange, MTN, Wave, Moov (Cote d'Ivoire).",
    )
    client_message = models.TextField(
        blank=True, default="", help_text="Message client lors de la réservation (UML)"
    )
    # Nouveau parcours : champs pour la demande
    description_probleme = models.TextField(
        blank=True, default="", help_text="Description du problème par le client"
    )
    # Nature de la demande (un TYPE, plus précis que du texte libre). Optionnel :
    # vide = non précisé (comportement historique conservé).
    demande_type = models.CharField(
        max_length=20,
        blank=True,
        default="",
        choices=[
            ("panne", "Panne / réparation"),
            ("maintenance", "Maintenance / entretien"),
            ("renovation", "Réaménagement / rénovation"),
            ("installation", "Installation / pose"),
            ("conseil", "Devis / conseil"),
            ("autre", "Autre"),
        ],
        help_text="Nature de la demande (panne, maintenance, rénovation, pose...)",
    )
    # Note vocale du client décrivant le besoin (URL du fichier audio). Optionnel.
    audio_probleme = models.CharField(
        max_length=500,
        blank=True,
        default="",
        help_text="URL d'une note vocale décrivant le besoin (facultatif)",
    )
    audio_probleme_transcript = models.TextField(
        blank=True,
        default="",
        help_text="Transcription texte automatique de la note vocale du besoin",
    )
    # Vidéo du client montrant le problème (URL du fichier vidéo). Optionnel,
    # capée à ~30 s côté client pour rester raisonnable sur un réseau mobile.
    video_probleme = models.CharField(
        max_length=500,
        blank=True,
        default="",
        help_text="URL d'une courte vidéo montrant le problème (facultatif)",
    )
    # Réponses du client aux questions dynamiques de la catégorie
    # (Category.template_exigences). Dict {key: valeur}. Défaut vide =
    # aucune question posée (catégorie STANDARD) → rétrocompatible.
    reponses_exigences = models.JSONField(
        default=dict,
        blank=True,
        help_text="Réponses du client aux questions dynamiques de la catégorie (clé → valeur).",
    )
    # Caution de visite de diagnostic (Phase 3). Optionnelle : quand le presta
    # doit se déplacer pour chiffrer, il demande une caution que le client paie
    # AVANT le déblocage de l'adresse exacte. Défauts 0/False = pas de caution
    # (parcours actuel inchangé). La caution est déductible du prix final.
    caution_montant = models.DecimalField(
        max_digits=12, decimal_places=2, default=0,
        help_text="Montant de la caution de visite (0 = pas de visite payante).",
    )
    caution_motif = models.CharField(
        max_length=300, blank=True, default="",
        help_text="Raison de la visite de diagnostic (affichée au client).",
    )
    caution_payee = models.BooleanField(
        default=False,
        help_text="La caution de visite a été réglée par le client.",
    )
    caution_deduite = models.BooleanField(
        default=False,
        help_text="La caution a été déduite du prix final (devis accepté).",
    )
    # No-show / annulation : la visite a-t-elle eu lieu ? Détermine qui garde la
    # caution en cas d'annulation (visite faite = presta la garde ; sinon =
    # remboursée au client).
    visite_effectuee = models.BooleanField(
        default=False,
        help_text="Le prestataire a effectué la visite de diagnostic.",
    )
    visite_effectuee_at = models.DateTimeField(null=True, blank=True)
    caution_remboursee = models.BooleanField(
        default=False,
        help_text="La caution a été remboursée au client (annulation avant visite).",
    )
    # Anti-contournement (Phase 4) : annulation jugée suspecte (ex. le client
    # annule juste après le déblocage de l'adresse exacte). Indicatif : sert au
    # score de fiabilité et à la détection de motifs répétés client+presta.
    annulation_suspecte = models.BooleanField(
        default=False,
        help_text="Annulation flaggée comme suspecte (anti-désintermédiation).",
    )
    # Radar anti-fuite (Phase 5) : caution payée + adresse exacte débloquée, mais
    # AUCUN devis envoyé (souvent suivi d'une annulation) → forte présomption que
    # le presta et le client se sont arrangés hors plateforme après la visite.
    visite_suspecte = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Radar : caution payée mais aucun devis → visite jugée suspecte.",
    )
    visite_suspecte_at = models.DateTimeField(null=True, blank=True)
    visite_suspecte_motif = models.CharField(
        max_length=255, blank=True, default="",
        help_text="Détail du signalement radar (pour l'admin).",
    )
    photos_probleme = models.JSONField(
        default=list, blank=True, help_text="URLs des photos du problème"
    )
    photos_avant = models.JSONField(
        default=list, blank=True, help_text="URLs des photos avant intervention"
    )
    photos_apres = models.JSONField(
        default=list, blank=True, help_text="URLs des photos après intervention"
    )
    disponibilites_client = models.CharField(
        max_length=255,
        blank=True,
        default="",
        help_text="Disponibilités du client: 'Matin, Après-midi, Lun-Mer'",
    )
    is_urgent = models.BooleanField(
        default=False, help_text="Intervention urgente demandée par le client"
    )
    urgence_surcharge_pct = models.PositiveSmallIntegerField(
        default=0,
        help_text="Surcharge urgence appliquée en % (ex: 20 = +20%)",
    )
    # Module BABIFIX SOS 24/7 (forfait deplacement express deductible + radar secteur)
    sos_mode = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Demande en mode depannage express BABIFIX SOS 24/7",
    )
    sos_is_night = models.BooleanField(
        default=False,
        help_text="True si declenchee en astreinte nuit (20h-06h) ou dimanche",
    )
    sos_fee_fcfa = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0,
        help_text="Forfait deplacement express garanti (1500 jour / 2500 nuit), deductible du devis final",
    )
    sos_sector = models.CharField(
        max_length=120,
        blank=True,
        default="",
        help_text="Commune ou secteur cible du radar SOS",
    )
    sos_expires_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Expiration du radar SOS multi-artisans",
    )
    sos_claimed_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Horodatage exact de prise en charge SOS par le premier artisan",
    )
    motif_refus_demande = models.TextField(
        blank=True,
        default="",
        help_text="Motif de refus de la demande par le prestataire",
    )

    prix_propose = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Prix proposé par le client (optionnel : si différent du tarif catalogue)",
    )
    # Champs de gestion de paiement sécurisé (Acompte / Solde)
    montant_verse = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=0,
        help_text="Montant déjà versé / bloqué (acompte)",
    )
    montant_restant = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=0,
        help_text="Montant restant dû à la fin de l'intervention",
    )
    # Fidélité (Phase 5) : remise appliquée sur ce que paie le CLIENT, ABSORBÉE
    # par BABIFIX (le net prestataire reste basé sur le devis complet).
    remise_fidelite = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=0,
        help_text="Remise fidélité (crédit) appliquée, absorbée par BABIFIX.",
    )
    acompte_valide = models.BooleanField(
        default=False,
        help_text="L'acompte a été payé et bloqué, le prestataire peut commencer",
    )
    solde_valide = models.BooleanField(
        default=False,
        help_text="Le solde a été payé, le prestataire peut être rémunéré",
    )
    # Séquestre : horodatage de libération des fonds vers le prestataire.
    # Null = fonds encore bloqués. Set par EscrowService.release_funds après
    # confirmation client. Sert aussi de garde d'idempotence.
    funds_released_at = models.DateTimeField(
        blank=True,
        null=True,
        help_text=(
            "Horodatage de libération escrow. Null = fonds encore bloqués. "
            "Set après client_confirme_prestation_at via EscrowService.release_funds."
        ),
    )
    # Remboursement dû au client (annulation / litige tranché en sa faveur),
    # en attente de virement manuel par l'admin.
    refund_owed_fcfa = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=0,
        help_text="Montant que la plateforme doit rembourser au client (en attente admin)",
    )
    refund_paid_at = models.DateTimeField(
        blank=True,
        null=True,
        help_text="Set par l'admin une fois le remboursement effectivement viré",
    )
    refund_status = models.CharField(
        max_length=12,
        blank=True,
        default="",
        help_text="'' | processing | paid | failed | manual : état du remboursement client.",
    )
    refund_reference = models.CharField(
        max_length=80,
        blank=True,
        default="",
        help_text="Référence externe du versement de remboursement (GeniusPay).",
    )
    cash_client_declared_at = models.DateTimeField(null=True, blank=True)
    cash_prestataire_confirmed_at = models.DateTimeField(null=True, blank=True)
    cash_admin_validated_at = models.DateTimeField(null=True, blank=True)
    cash_flow_status = models.CharField(
        max_length=32,
        choices=CashFlowStatus.choices,
        default=CashFlowStatus.NA,
        blank=True,
    )
    cash_refusal_motif = models.CharField(max_length=500, blank=True, default="")
    # Commission 18% - calcul automatique
    commission = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Commission BABIFIX 18% calculée automatiquement",
    )
    # Idempotence paiement - évite double paiement
    idempotency_key = models.CharField(
        max_length=64,
        unique=True,
        null=True,
        blank=True,
        help_text="Clé d'idempotence pour les paiements",
    )
    # Masquage telephone - ZEGOCLOUD
    appel_masque = models.BooleanField(
        default=False, help_text="Appel masquevia ZEGOCLOUD"
    )
    numero_masque = models.CharField(
        max_length=20,
        blank=True,
        default="",
        help_text="Numero masque temporaire pour appel ZEGOCLOUD",
    )
    # Idempotence paiement - [DEPRECATED] Utiliser Payment.idempotency_key
    # Ce champ est en doublon avec la definition ci-dessus (ligne 280).
    # TODO: Supprimer apres migration des donnees
    client_user = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="babifix_reservations_as_client",
    )
    prestataire_user = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="babifix_reservations_as_prestataire",
    )
    assigned_provider = models.ForeignKey(
        "Provider",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="reservations",
    )
    # B2B : rattachement éventuel à un site géré par un compte professionnel
    pro_site = models.ForeignKey(
        "ProSite",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="reservations",
        help_text="Site B2B concerné (intervention déclarée par un compte pro)",
    )
    # Programme de fidélité : points déjà attribués au client pour cette prestation ?
    fidelite_awarded = models.BooleanField(default=False)
    # Flux paiement après prestation (UML + plan BABIFIX)
    # Horodatage du DÉBUT d'intervention (presta « Démarrer ») : permet de
    # chronométrer la prestation et d'afficher sa durée (preuve horodatée).
    intervention_started_at = models.DateTimeField(null=True, blank=True)
    prestation_terminee_at = models.DateTimeField(null=True, blank=True)
    client_confirme_prestation_at = models.DateTimeField(null=True, blank=True)
    # Protocole terrain B2C : QR d'arrivee (anti-apprenti), H-45/H-30, video 10s, 48h, cash exact
    arrival_qr_verified = models.BooleanField(
        default=False,
        help_text="Scan QR Code d'arrivee effectue par le client sur place (condition de garantie)",
    )
    arrival_qr_verified_at = models.DateTimeField(null=True, blank=True)
    arrival_qr_token = models.CharField(
        max_length=80,
        blank=True,
        default="",
        help_text="Jeton QR anti-apprenti propre a la mission",
    )
    garantie_active = models.BooleanField(
        default=False,
        help_text="Garantie reprise gratuite active (7 a 14 jours)",
    )
    garantie_jours = models.PositiveSmallIntegerField(
        default=7,
        help_text="Duree garantie reprise gratuite (7 a 14 jours)",
    )
    garantie_expire_at = models.DateTimeField(null=True, blank=True)
    garantie_annulee_motif = models.CharField(max_length=255, blank=True, default="")
    cash_client_declared_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Montant exact saisi par le client lors du reglement especes",
    )
    cash_prestataire_confirmed_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Montant exact confirme recu par le prestataire en especes",
    )
    en_route_notified_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Horodatage alerte H-45 de mise en route",
    )
    en_route_confirmed_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Confirmation de mise en route par le prestataire",
    )
    reassigned_ghost_count = models.PositiveSmallIntegerField(
        default=0,
        help_text="Nombre de reassignations H-30 anti-fantome",
    )
    preuve_video_cloture_url = models.CharField(
        max_length=500,
        blank=True,
        default="",
        help_text="Preuve video 10s (ou photo) obligatoire de panne resolue avant declenchement 48h",
    )
    preuve_video_cloture_duree_sec = models.PositiveSmallIntegerField(default=0)
    cloture_countdown_end_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Echeance 48h apres preuve de cloture avant liberation auto du sequestre",
    )
    # Motif d'annulation saisi par le client (stats admin + info presta).
    cancellation_reason = models.CharField(max_length=255, blank=True, default="")
    # Détail d'annulation (utilisés par CancellationService : règles de
    # remboursement/pénalité). Ces colonnes avaient été retirées par erreur du
    # modèle (0057) puis droppées (0071), cassant le service et ses tests → on
    # les rétablit. Tout est optionnel/nullable (aucun impact sur l'existant).
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancellation_by = models.CharField(max_length=20, blank=True, default="")
    cancellation_stage = models.CharField(max_length=30, blank=True, default="")
    cancellation_motif = models.TextField(blank=True, default="")
    # Date prévue de l'intervention (choisie par le client au moment de la
    # réservation). Sert à empêcher de démarrer avant le jour prévu et à
    # détecter les conflits d'agenda du prestataire.
    scheduled_date = models.DateField(null=True, blank=True)
    preuve_photos = models.JSONField(default=list, blank=True)
    dispute_ouverte = models.BooleanField(default=False, db_index=True)
    payment_client_note = models.TextField(
        blank=True,
        default="",
        help_text="Message optionnel du client au moment du paiement",
    )
    # Journal client (témoignage, photos avant/apres)
    client_journal_note = models.TextField(
        blank=True, default="",
        help_text="Commentaire libre du client à la fin de l'intervention",
    )
    client_journal_updated_at = models.DateTimeField(blank=True, null=True)
    client_photos_avant = models.JSONField(blank=True, default=list)
    client_photos_apres = models.JSONField(blank=True, default=list)

    def __str__(self):
        return self.reference

    def contact_allowed(self) -> bool:
        """Appel / message autorisés UNIQUEMENT après accord entre les deux
        acteurs : le prestataire a accepté la demande (statut au-delà de
        DEMANDE_ENVOYEE), et la réservation n'est ni en attente ni annulée.

        Tant que c'est False : ni le client ni le prestataire ne peuvent
        s'appeler ou s'envoyer un message : protège le prestataire du démarchage
        avant qu'il se soit engagé.
        """
        blocked = {
            Reservation.Status.DEMANDE_ENVOYEE,
            Reservation.Status.PENDING,
            Reservation.Status.CANCELLED,
        }
        return self.statut not in blocked

    def save(self, *args, **kwargs):
        if isinstance(self.montant, str):
            cleaned = (
                self.montant.replace("FCFA", "")
                .replace("F CFA", "")
                .replace("francs CFA", "")
                .replace(" ", "")
                .replace(",", ".")
                .strip()
            )
            try:
                self.montant = Decimal(cleaned or "0")
            except InvalidOperation:
                self.montant = Decimal("0")

        if self.montant:
            montant_decimal = (
                self.montant
                if isinstance(self.montant, Decimal)
                else Decimal(str(self.montant))
            )
            if montant_decimal > 0:
                self.montant = montant_decimal
                # Priorité au devis ACCEPTÉ (un seul possible) ; sinon dernier
                # ENVOYÉ ; sinon fallback historique 18 %. Empêche qu'un nouveau
                # ENVOYÉ posté après acceptation écrase la commission négociée.
                # IMPORTANT : `devis_set` est une relation inverse → elle exige
                # que la réservation ait DÉJÀ un PK. À la CRÉATION (pas encore
                # d'ID), y accéder lève « instance needs to have a primary key
                # value before this relationship can be used » → 500. On ne la
                # consulte donc que pour une réservation déjà enregistrée.
                devis = None
                if self.pk:
                    devis = (
                        self.devis_set.filter(statut="ACCEPTE")
                        .order_by("-created_at")
                        .first()
                        or self.devis_set.filter(statut="ENVOYE")
                        .order_by("-created_at")
                        .first()
                    )
                if devis and devis.commission_montant:
                    self.commission = Decimal(str(devis.commission_montant))
                else:
                    self.commission = montant_decimal * Decimal("0.18")
        # Calcul des montants restants pour la sécurisation
        self.montant_restant = (self.montant or 0) - (self.montant_verse or 0)
        super().save(*args, **kwargs)


class ReservationStatusHistory(models.Model):
    """Historique des changements de statut d'une réservation."""
    reservation = models.ForeignKey(
        Reservation,
        on_delete=models.CASCADE,
        related_name="status_history",
    )
    old_status = models.CharField(
        max_length=40,
        blank=True,
        default="",
        help_text="Ancien statut (vide si création)",
    )
    new_status = models.CharField(
        max_length=40,
        help_text="Nouveau statut",
    )
    changed_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        help_text="Utilisateur ayant effectué le changement",
    )
    comment = models.TextField(
        blank=True,
        default="",
        help_text="Commentaire optionnel",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["reservation", "-created_at"])]

    def __str__(self):
        return f"{self.reservation.reference}: {self.old_status} → {self.new_status}"


class Dispute(models.Model):
    class Priority(models.TextChoices):
        HIGH = "Haute", "Haute"
        MEDIUM = "Moyenne", "Moyenne"
        LOW = "Basse", "Basse"

    class Decision(models.TextChoices):
        OPEN = "En cours", "En cours"
        REFUND = "Rembourser client", "Rembourser client"
        RELEASE = "Liberer paiement", "Liberer paiement"
        SPLIT = "Partage partiel", "Partage partiel"

    reference = models.CharField(max_length=40, unique=True)
    motif = models.CharField(max_length=200)
    client = models.CharField(max_length=120)
    prestataire = models.CharField(max_length=120)
    priorite = models.CharField(
        max_length=10, choices=Priority.choices, default=Priority.MEDIUM
    )
    decision = models.CharField(
        max_length=30, choices=Decision.choices, default=Decision.OPEN
    )
    # v2 : lien vers la réservation concernée
    reservation = models.ForeignKey(
        "Reservation",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="disputes",
    )
    # Catégorie du litige (sélection client à l'ouverture).
    categorie = models.CharField(
        max_length=32,
        db_index=True,
        default="autre",
        choices=[
            ("travail_non_fait", "Travail non réalisé"),
            ("travail_bacle", "Travail bâclé / mal fait"),
            ("presta_absent", "Prestataire absent / pas venu"),
            ("retard", "Retard important"),
            ("prix_non_conforme", "Prix non conforme au devis"),
            ("degats", "Dégâts causés"),
            ("comportement", "Comportement inapproprié"),
            ("autre", "Autre"),
        ],
    )
    # Preuves jointes par chaque partie (URLs d'images).
    photos_client = models.JSONField(blank=True, default=list)
    photos_prestataire = models.JSONField(blank=True, default=list)
    # Version du prestataire (droit de réponse au litige).
    prestataire_response = models.TextField(blank=True, default="")
    prestataire_response_at = models.DateTimeField(blank=True, null=True)
    # Décision admin (traçabilité).
    decided_at = models.DateTimeField(blank=True, null=True)
    decided_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="disputes_decided",
    )
    decision_note = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True, null=True)

    def __str__(self):
        return self.reference


class Payment(models.Model):
    class State(models.TextChoices):
        COMPLETE = "Complete", "Complete"
        PENDING = "Pending", "Pending"
        DISPUTE = "Litige", "Litige"

    class TypePaiement(models.TextChoices):
        MOBILE_MONEY = "MOBILE_MONEY", "Mobile Money"
        ESPECES = "ESPECES", "Especes"
        CARTE = "CARTE", "Carte"

    reference = models.CharField(max_length=40, unique=True)
    client = models.CharField(max_length=120)
    prestataire = models.CharField(max_length=120)
    montant = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        help_text="Montant en francs CFA",
    )
    commission = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=0,
        help_text="Commission en francs CFA",
    )
    etat = models.CharField(max_length=20, choices=State.choices, default=State.PENDING)
    reservation = models.ForeignKey(
        "Reservation",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="payments",
    )
    type_paiement = models.CharField(
        max_length=24,
        choices=TypePaiement.choices,
        default=TypePaiement.ESPECES,
    )
    reference_externe = models.CharField(
        max_length=64,
        blank=True,
        default="",
        help_text=" Référence GeniusPay ou autre externe",
    )
    valide_par_admin = models.BooleanField(
        default=False,
        help_text="Validé par admin pour les espèces",
    )
    # Idempotence - empêche double paiement
    idempotency_key = models.CharField(
        max_length=64,
        unique=True,
        null=True,
        blank=True,
        db_index=True,
        help_text="Clé d'idempotence pour éviter les doublons",
    )
    idempotency_used_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Date d'utilisation de la clé",
    )
    created_at = models.DateTimeField(
        default=timezone.now,
        db_index=True,
        help_text="Date de création du paiement",
    )

    def __str__(self):
        return self.reference


class Category(models.Model):
    nom = models.CharField(max_length=80, unique=True)
    description = models.TextField(blank=True, default="")
    icone_url = models.CharField(max_length=500, blank=True, default="")
    icone_slug = models.CharField(
        max_length=64,
        blank=True,
        default="",
        db_index=True,
        help_text="Slug → static/category-icons/{slug}.svg (SVG multicolore ; remplaçable par export IconScout sous licence, même nom de fichier).",
    )
    ordre_affichage = models.PositiveSmallIntegerField(default=0)
    services = models.PositiveIntegerField(default=0)
    reservations = models.PositiveIntegerField(default=0)
    is_deleted = models.BooleanField(default=False, db_index=True, help_text="Soft delete: l'admin a masqué cette catégorie, elle ne s'affiche plus mais les anciennes données sont conservées.")
    actif = models.BooleanField(default=True, help_text="Visible sur les apps (désactivable temporairement)")

    class ProfilDevis(models.TextChoices):
        STANDARD = "STANDARD", "Standard (photos + description)"
        SURFACE = "SURFACE", "Surface / m² (peinture, carrelage)"
        FORFAIT = "FORFAIT", "Forfait / quantités (ménage, jardinage)"
        DIAGNOSTIC = "DIAGNOSTIC", "Diagnostic (plomberie, élec, clim)"

    # Profil de devis : décide quel volet de questions s'affiche au moment de la
    # demande. Défaut STANDARD = comportement actuel (photos + description), donc
    # les catégories existantes ne changent pas tant qu'on ne les reconfigure pas.
    profil_devis = models.CharField(
        max_length=16,
        choices=ProfilDevis.choices,
        default=ProfilDevis.STANDARD,
        db_index=True,
        help_text="Profil de devis : oriente les questions posées au client. STANDARD = formulaire actuel inchangé.",
    )
    # Template d'exigences propre au métier : liste JSON de questions
    # dynamiques (ex. [{\"key\":\"surface_m2\",\"label\":\"Surface (m²)\",\"type\":\"number\"}]).
    # Défaut vide → l'app affiche le formulaire actuel (rétrocompatible).
    template_exigences = models.JSONField(
        default=list,
        blank=True,
        help_text="Questions dynamiques (liste JSON) propres à la catégorie. Vide = formulaire actuel.",
    )

    class RegimeKyc(models.TextChoices):
        STANDARD_TERRAIN = "STANDARD_TERRAIN", "Standard terrain (CNI + Selfie)"
        SENSIBLE_CASIER = "SENSIBLE_CASIER", "Sensible domicile (Casier + Reference + Entretien)"

    regime_kyc = models.CharField(
        max_length=24,
        choices=RegimeKyc.choices,
        default=RegimeKyc.STANDARD_TERRAIN,
        db_index=True,
        help_text="Niveau de verification KYC requis pour cette categorie.",
    )
    groupe = models.CharField(
        max_length=40,
        blank=True,
        default="Maison & BTP",
        db_index=True,
        help_text="Univers principal (ex: Depannage & Fluides, BTP & Renovation, Aide & Domicile, Beaute & Evenements, Auto & Mobilite, Tech & Bureautique).",
    )
    search_keywords = models.TextField(
        blank=True,
        default="",
        help_text="Mots-cles et symptomes associes pour la recherche intelligente (separes par des virgules).",
    )
    registration_questions = models.JSONField(
        default=list,
        blank=True,
        help_text="Questions dynamiques posees au prestataire lors de son inscription dans ce metier.",
    )
    supports_sos = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Eligible au depannage express BABIFIX SOS 24/7 (plomberie, electricite, serrurerie, climatisation).",
    )

    class Meta:
        ordering = ["ordre_affichage", "nom"]

    def __str__(self):
        return self.nom


class CategoryCommission(models.Model):
    """Taux de commission par catégorie."""

    category = models.OneToOneField(
        Category,
        on_delete=models.CASCADE,
        related_name="commission",
    )
    commission_rate = models.PositiveSmallIntegerField(
        default=10,
        help_text="Taux de commission en pourcentage (ex: 10 = 10%)",
    )
    actif = models.BooleanField(default=True)

    class Meta:
        verbose_name = "Commission catégorie"
        verbose_name_plural = "Commissions catégories"

    def __str__(self):
        return f"{self.category.nom} · {self.commission_rate}%"


class Notification(models.Model):
    """Notification persistante par utilisateur (centre de notifications in-app)."""

    class NotifType(models.TextChoices):
        RESERVATION = "reservation", "Réservation"
        MESSAGE = "message", "Message"
        VALIDATION = "validation", "Validation compte"
        BROADCAST = "broadcast", "Annonce"
        PAYMENT = "payment", "Paiement"
        DISPUTE = "dispute", "Litige"
        GENERAL = "general", "Général"

    title = models.CharField(max_length=200)
    body = models.TextField(blank=True, default="")
    time = models.CharField(max_length=80, default="A l instant")
    notif_type = models.CharField(
        max_length=20,
        choices=NotifType.choices,
        default=NotifType.GENERAL,
    )
    reference = models.CharField(
        max_length=60,
        blank=True,
        default="",
        help_text="Référence liée (réservation, litige…)",
    )
    lu = models.BooleanField(default=False, db_index=True)
    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="babifix_notifications",
        help_text="None = notification admin globale",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.title


class ClientSavedAddress(models.Model):
    """Carnet d'adresses du client (Maison, Bureau, Chez maman…).

    Permet de NE PAS confondre « où je suis maintenant » et « où doit avoir lieu
    l'intervention ». Le client peut enregistrer plusieurs lieux et les réutiliser
    au moment de réserver, plutôt que d'envoyer systématiquement sa position GPS.
    """
    user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="babifix_saved_addresses"
    )
    label = models.CharField(
        max_length=60, help_text="Nom du lieu : Maison, Bureau, Chez maman…"
    )
    latitude = models.FloatField()
    longitude = models.FloatField()
    address_label = models.CharField(max_length=255, blank=True, default="")
    address_repere = models.CharField(
        max_length=300, blank=True, default="",
        help_text="Repère textuel : « à côté de la pharmacie X »",
    )
    is_default = models.BooleanField(
        default=False, help_text="Adresse proposée en premier (domicile principal)."
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-is_default", "-updated_at"]
        indexes = [models.Index(fields=["user", "is_default"])]

    def __str__(self):
        return f"{self.label} ({self.user_id})"


class DeviceToken(models.Model):
    """Jeton FCM (Firebase Cloud Messaging) par appareil : Phase 2 push mobile."""

    class Platform(models.TextChoices):
        ANDROID = "android", "Android"
        IOS = "ios", "iOS"
        WEB = "web", "Web"

    user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="fcm_device_tokens"
    )
    # 191 = limite index UNIQUE MySQL utf8mb4 (InnoDB ~1000 octets) ; jeton FCM < ~200 car.
    token = models.CharField(max_length=191, unique=True, db_index=True)
    platform = models.CharField(
        max_length=16, choices=Platform.choices, default=Platform.ANDROID
    )

    class App(models.TextChoices):
        CLIENT = "client", "Application Client (BABIFIX)"
        PRO = "pro", "Application Prestataire (BABIFIX PRO)"

    # Application d'origine du jeton : permet d'envoyer la notification au BON
    # destinataire (un push « client » ne doit pas arriver sur l'app presta).
    app = models.CharField(
        max_length=12, choices=App.choices, default=App.CLIENT, db_index=True
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]

    def __str__(self):
        return f"{self.user_id}:{self.token[:20]}…"


class SystemSetting(models.Model):
    commission = models.PositiveIntegerField(default=10)
    auto_validation = models.BooleanField(default=False)
    maintenance = models.BooleanField(default=False)
    mode_paiement = models.CharField(
        max_length=120,
        default="Especes + Orange Money, MTN MoMo, Wave, Moov (CI)",
    )

    def __str__(self):
        return "BABIFIX Settings"


class UserProfile(models.Model):
    class Role(models.TextChoices):
        CLIENT = "client", "Client"
        PRESTATAIRE = "prestataire", "Prestataire"
        ADMIN = "admin", "Admin"

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="profile")
    role = models.CharField(max_length=20, choices=Role.choices)
    active = models.BooleanField(default=True)
    phone_e164 = models.CharField(max_length=24, blank=True, default="")
    country_code = models.CharField(max_length=5, blank=True, default="CI")
    # v2 : Reinitialisation mot de passe
    reset_token = models.CharField(max_length=80, blank=True, default="", db_index=True)
    reset_token_created_at = models.DateTimeField(null=True, blank=True)
    # v2 : Verification email
    email_verified = models.BooleanField(default=False)
    email_verify_token = models.CharField(
        max_length=80, blank=True, default="", db_index=True
    )
    # Soft delete
    is_deleted = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Soft delete - compte desactive si True",
    )
    deleted_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Date de suppression soft",
    )
    # v2 : Parrainage (ReferralService)
    referral_code = models.CharField(
        max_length=20, blank=True, default="", db_index=True,
        help_text="Code de parrainage unique"
    )
    recommended_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="filleuls",
        help_text="Parrain qui a invite cet utilisateur"
    )
    referral_code_used = models.CharField(
        max_length=20, blank=True, default="",
        help_text="Code de parrainage utilise a l'inscription"
    )
    referral_credits_earned = models.DecimalField(
        max_digits=10, decimal_places=2, default=0,
        help_text="Credits gagnes via parrainage"
    )
    referral_bonus_applied = models.BooleanField(
        default=False,
        help_text="Bonus premiere reservation applique"
    )
    whatsapp_opt_in = models.BooleanField(
        default=True,
        help_text="Accepte de recevoir des notifications WhatsApp",
    )
    # Programme de fidélité client (points cumulés à chaque prestation terminée)
    points_fidelite = models.PositiveIntegerField(
        default=0,
        help_text="Points de fidélité cumulés (1 point par tranche de 1 000 FCFA dépensée)",
    )
    fidelite_credit_fcfa = models.DecimalField(
        max_digits=10, decimal_places=2, default=0,
        help_text="Crédit de réduction obtenu en convertissant des points de fidélité",
    )
    # Score de fiabilité CLIENT (Phase 4) : surtout anti-contournement : baisse
    # si le client annule juste après le déblocage de l'adresse (soupçon de
    # désintermédiation). Indicatif pour l'instant (aucun blocage).
    fiabilite_score = models.PositiveSmallIntegerField(
        default=100,
        help_text="Score de fiabilité client 0-100 (indicatif). 100 = neutre.",
    )
    # Photo de profil (avatar) : URL servie (disque local ou Cloudinary).
    avatar_url = models.TextField(
        blank=True, default="",
        help_text="URL de la photo de profil de l'utilisateur",
    )

    def __str__(self):
        return f"{self.user.username} ({self.role})"


class SiteContent(models.Model):
    """Contenu éditable (vitrine, liens stores, textes)."""

    key = models.SlugField(max_length=80, unique=True)
    value = models.TextField(blank=True, default="")
    json_value = models.JSONField(null=True, blank=True)

    def __str__(self):
        return self.key


class Conversation(models.Model):
    client = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="babifix_conversations_as_client",
    )
    prestataire = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="babifix_conversations_as_prestataire",
    )
    reservation = models.OneToOneField(
        "Reservation",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="chat_conversation",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=["client", "prestataire"]),
        ]

    def __str__(self):
        return f"{self.client_id}-{self.prestataire_id}"


class Call(models.Model):
    """Appel audio/vidéo entre client et prestataire (via LiveKit).

    Le modèle a été perdu lors d'une migration mais la table
    `adminpanel_call` existe encore en DB : on la remappe.
    """
    class Kind(models.TextChoices):
        VOICE = "VOICE", "Audio"
        VIDEO = "VIDEO", "Vidéo"

    class Status(models.TextChoices):
        RINGING  = "RINGING",  "Sonne"
        ANSWERED = "ANSWERED", "Décroché"
        REJECTED = "REJECTED", "Refusé"
        ENDED    = "ENDED",    "Terminé"
        MISSED   = "MISSED",   "Manqué"

    room_name = models.CharField(max_length=80, default="")
    kind = models.CharField(max_length=8, choices=Kind.choices, default=Kind.VOICE)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.RINGING)

    caller = models.ForeignKey(
        "auth.User", on_delete=models.CASCADE,
        related_name="calls_initiated",
    )
    callee = models.ForeignKey(
        "auth.User", on_delete=models.CASCADE,
        related_name="calls_received",
    )
    reservation = models.ForeignKey(
        "Reservation", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="calls",
    )

    started_at = models.DateTimeField(auto_now_add=True)
    answered_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    duration_seconds = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["-id"]
        verbose_name = "Appel"
        verbose_name_plural = "Appels"


class Message(models.Model):
    class Kind(models.TextChoices):
        USER = "USER", "Message utilisateur"
        DEVIS_CARD = "DEVIS_CARD", "Carte devis ancrée"
        SYSTEM = "SYSTEM", "Événement système"

    conversation = models.ForeignKey(
        Conversation,
        on_delete=models.CASCADE,
        related_name="messages",
    )
    sender = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="babifix_messages_sent"
    )
    body = models.TextField(
        blank=True,
        default="",
        validators=[MaxLengthValidator(5000)],
        help_text="Maximum 5000 caractères",
    )
    # Type de message : USER = libre ; DEVIS_CARD = devis figé ancré au fil ;
    # SYSTEM = événement (démarrage/fin/paiement). Permet d'injecter cartes
    # devis et événements dans le fil de chat unique de chaque réservation.
    kind = models.CharField(
        max_length=16,
        choices=Kind.choices,
        default=Kind.USER,
        db_index=True,
        help_text=(
            "USER = message libre. DEVIS_CARD = devis figé ancré au fil. "
            "SYSTEM = événement (démarrage/fin/paiement)."
        ),
    )
    # Données structurées pour les messages DEVIS_CARD / SYSTEM
    # (montants, références, statuts…).
    payload_json = models.JSONField(
        blank=True,
        null=True,
        help_text=(
            "Données structurées pour les messages DEVIS_CARD/SYSTEM "
            "(montants, références, statuts…)."
        ),
    )
    image = models.ImageField(upload_to="babifix_chat/", blank=True)
    # Note vocale (enregistrement audio envoyé dans le fil, façon WhatsApp).
    audio = models.FileField(upload_to="babifix_chat_audio/", blank=True)
    audio_duration = models.PositiveIntegerField(
        default=0, help_text="Durée de la note vocale en secondes (affichage UI)."
    )
    audio_transcript = models.TextField(
        blank=True,
        default="",
        help_text="Transcription texte de la note vocale (fr).",
    )
    reply_to = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="replies",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    lu = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Lu par le destinataire (pas l’expéditeur)",
    )
    deleted = models.BooleanField(default=False, db_index=True)

    class Meta:
        ordering = ["created_at"]

    def __str__(self):
        return f"Msg {self.pk}"


class Rating(models.Model):
    """Avis client sur prestataire après prestation (diagramme UML + activité notation)."""

    reservation = models.OneToOneField(
        Reservation,
        on_delete=models.CASCADE,
        related_name="rating",
    )
    client = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="babifix_ratings_given",
    )
    provider = models.ForeignKey(
        Provider,
        on_delete=models.CASCADE,
        related_name="ratings",
    )
    note = models.PositiveSmallIntegerField()  # 1-5
    commentaire = models.TextField(blank=True, default="")
    # Photos jointes à l’avis (data URLs base64 image/*, liste courte : MVP)
    photo_attachments = models.JSONField(default=list, blank=True)
    voice_note_url = models.CharField(
        max_length=500,
        blank=True,
        default="",
        help_text="URL de la note vocale (fichier audio uploadé)",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __init__(self, *args, **kwargs):
        if "client_user" in kwargs and "client" not in kwargs:
            kwargs["client"] = kwargs.pop("client_user")
        super().__init__(*args, **kwargs)

    @property
    def client_user(self):
        return self.client

    def __str__(self):
        return f"Rating {self.note} · {self.reservation_id}"


class Actualite(models.Model):
    """Actualités / annonces pour apps client & prestataire (hors blog complet)."""

    class CategorieTag(models.TextChoices):
        NOUVEAU_PRESTATAIRE = "nouveau_prestataire", "Nouveau prestataire"
        PAIEMENT = "paiement", "Paiement / Mobile Money"
        PROMO = "promo", "Promotion"
        MAINTENANCE = "maintenance", "Maintenance"
        GENERAL = "general", "Général"

    class Cible(models.TextChoices):
        CLIENT = "client", "Client uniquement"
        PRESTATAIRE = "prestataire", "Prestataire uniquement"
        TOUS = "tous", "Tous les utilisateurs"

    titre = models.CharField(max_length=150)
    description = models.TextField()
    image = models.ImageField(upload_to="actualites/", blank=True)
    date_publication = models.DateTimeField(auto_now_add=True)
    publie = models.BooleanField(default=False, db_index=True)
    categorie_tag = models.CharField(
        max_length=40,
        choices=CategorieTag.choices,
        default=CategorieTag.GENERAL,
    )
    icone_key = models.CharField(
        max_length=40,
        blank=True,
        default="",
        help_text="Clé simple (ex. megaphone) pour UI",
    )
    cible = models.CharField(
        max_length=20,
        choices=Cible.choices,
        default=Cible.TOUS,
        db_index=True,
        help_text="Audience : client uniquement, prestataire uniquement, ou tous",
    )
    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="actualites_crees",
    )

    class Meta:
        ordering = ["-date_publication"]
        verbose_name = "Actualité"
        verbose_name_plural = "Actualités"

    def __str__(self):
        return self.titre


class AdminAuditLog(models.Model):
    """Trace chaque action admin : validation prestataire, décision litige, action bulk."""

    class ActionType(models.TextChoices):
        PROVIDER_ACCEPTED = "provider_accepted", "Prestataire accepté"
        PROVIDER_REFUSED = "provider_refused", "Prestataire refusé"
        PROVIDER_SUSPENDED = "provider_suspended", "Prestataire suspendu"
        LITIGE_RESOLVED = "litige_resolved", "Litige résolu"
        BULK_ACCEPT = "bulk_accept", "Validation en masse"
        BULK_REFUSE = "bulk_refuse", "Refus en masse"
        PAYMENT_VALIDATED = "payment_validated", "Paiement validé"
        OTHER = "other", "Autre"

    admin_user = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="audit_logs",
    )
    action = models.CharField(
        max_length=40, choices=ActionType.choices, default=ActionType.OTHER
    )
    target_type = models.CharField(max_length=40, blank=True, default="")
    target_id = models.IntegerField(null=True, blank=True)
    target_label = models.CharField(max_length=200, blank=True, default="")
    details = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Journal admin"

    def __init__(self, *args, **kwargs):
        ip_val = kwargs.pop("ip_address", None)
        before_val = kwargs.pop("before", None)
        after_val = kwargs.pop("after", None)
        super().__init__(*args, **kwargs)
        if any(v is not None for v in (ip_val, before_val, after_val)):
            det = dict(self.details or {})
            if ip_val is not None:
                det["ip_address"] = ip_val
            if before_val is not None:
                det["before"] = before_val
            if after_val is not None:
                det["after"] = after_val
            self.details = det

    @property
    def ip_address(self) -> str:
        return str((self.details or {}).get("ip_address") or "")

    @property
    def before(self):
        return (self.details or {}).get("before")

    @property
    def after(self):
        return (self.details or {}).get("after")

    def __str__(self):
        user = self.admin_user.username if self.admin_user else "système"
        return f"[{self.action}] {user} · {self.target_label}"


def recalc_provider_rating_stats(provider: Provider) -> None:
    from django.db.models import Avg, Count

    agg = Rating.objects.filter(provider=provider).aggregate(
        avg=Avg("note"), cnt=Count("id")
    )
    provider.average_rating = float(agg["avg"] or 0)
    provider.rating_count = agg["cnt"] or 0
    provider.save(update_fields=["average_rating", "rating_count"])
    try:
        from .services.reliability_service import ReliabilityService
        ReliabilityService.check_auto_suspension(provider)
    except Exception:
        pass


class PrestataireAvailabilitySlot(models.Model):
    """Créneaux de disponibilité d'un prestataire."""

    provider = models.ForeignKey(
        Provider,
        on_delete=models.CASCADE,
        related_name="availability_slots",
    )
    jour_semaine = models.PositiveSmallIntegerField(
        help_text="0 = lundi, 6 = dimanche",
    )
    heure_debut = models.TimeField()
    heure_fin = models.TimeField()
    actif = models.BooleanField(default=True)

    class Meta:
        ordering = ["jour_semaine", "heure_debut"]
        unique_together = ["provider", "jour_semaine", "heure_debut"]

    def __str__(self):
        return f"{self.provider.nom} · Jour {self.jour_semaine} {self.heure_debut}-{self.heure_fin}"


class PrestataireUnavailability(models.Model):
    """Périodes d'indisponibilité d'un prestataire."""

    provider = models.ForeignKey(
        Provider,
        on_delete=models.CASCADE,
        related_name="unavailabilities",
    )
    date_debut = models.DateField()
    date_fin = models.DateField()
    motif = models.CharField(max_length=200, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date_debut"]

    def __str__(self):
        return f"{self.provider.nom} · {self.date_debut} à {self.date_fin}"


# Import des modèles v2 (ClientRating) : doit rester en bas pour éviter les imports circulaires
from .models_v2 import ClientRating  # noqa: E402, F401


class ClientFavorite(models.Model):
    """Prestataires favoris pour un client."""

    client = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="favoris",
    )
    provider = models.ForeignKey(
        Provider,
        on_delete=models.CASCADE,
        related_name="favoris_par",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ["client", "provider"]
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.client.username} ♥ {self.provider.nom}"


class Devis(models.Model):
    """Modèle de devis pour le nouveau parcours de réservation."""

    class Statut(models.TextChoices):
        BROUILLON = "BROUILLON", "Brouillon"
        ENVOYE = "ENVOYE", "Envoyé"
        ACCEPTE = "ACCEPTE", "Accepté"
        REFUSE = "REFUSE", "Refusé"
        EXPIRE = "EXPIRE", "Expiré"

    reference = models.CharField(max_length=20, unique=True)
    reservation = models.ForeignKey(
        "Reservation", on_delete=models.CASCADE, related_name="devis_set"
    )
    prestataire = models.ForeignKey(
        "Provider", on_delete=models.CASCADE, related_name="devis_crees"
    )

    diagnostic = models.TextField(help_text="Analyse du problème par le prestataire")

    date_proposee = models.DateField(null=True, blank=True)
    heure_debut = models.TimeField(null=True, blank=True)
    heure_fin = models.TimeField(null=True, blank=True)

    sous_total = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    total_fournitures = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=0,
        help_text="Ligne A : pieces detachees et fournitures (0 % de commission BABIFIX)",
    )
    total_main_oeuvre = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=0,
        help_text="Ligne B : main d'oeuvre (unique assiette de la commission BABIFIX)",
    )
    commission_rate = models.IntegerField(
        default=18, help_text="Taux total plateforme sur main d'oeuvre (Standard 18 %, Silver 13 %, Gold 8 %)"
    )
    commission_part_pro_pct = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=Decimal("12.00"),
        help_text="Part de commission prelevee au prestataire sur la main d'oeuvre (ex: 12 %)",
    )
    frais_garantie_client_pct = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=Decimal("6.00"),
        help_text="Part Frais de garantie factures au client sur la main d'oeuvre (ex: 6 %)",
    )
    commission_pro_montant = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=0,
        help_text="Montant deduit de la main d'oeuvre prestataire (ex: 12 %)",
    )
    frais_garantie_client_montant = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=0,
        help_text="Montant Frais de garantie factures au client (ex: 6 %)",
    )
    commission_montant = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    net_prestataire = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    remise = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=0,
        help_text="Remise commerciale accordée au client (déduite de la main d'œuvre en priorité).",
    )
    total_ttc = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    fournitures_mode = models.CharField(
        max_length=24,
        default="SEQUESTRE",
        choices=[
            ("SEQUESTRE", "Cantonne en sequestre client"),
            ("QUINCAILLERIE", "Versement direct quincaillerie partenaire"),
        ],
    )
    hardware_partner = models.ForeignKey(
        "HardwarePartner",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="devis_associes",
    )
    fournitures_facture_url = models.CharField(max_length=500, blank=True, default="")
    # Photos jointes par le prestataire au devis (diagnostic visuel).
    photos_prestataire = models.JSONField(blank=True, default=list)

    note_prestataire = models.TextField(blank=True, default="")
    # Motif fourni par le client lorsqu'il REFUSE le devis (affiché au presta).
    refus_motif = models.TextField(blank=True, default="")
    validite_jours = models.IntegerField(default=7)

    # Devis en 2 temps. Une ESTIMATION est indicative (fourchette prix_min-max),
    # NON payable : le client la voit puis attend le devis FERME. Défaut False =
    # devis ferme (comportement actuel, payable comme aujourd'hui).
    est_estimation = models.BooleanField(
        default=False,
        help_text="True = estimation indicative (fourchette, non payable) ; False = devis ferme.",
    )
    prix_min = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    prix_max = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    statut = models.CharField(
        max_length=20, choices=Statut.choices, default=Statut.BROUILLON
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def save(self, *args, **kwargs):
        if not self.reference:
            year = timezone.now().year
            # On regarde le PLUS GRAND numéro existant (et pas le count) pour
            # éviter les doublons quand un devis a été supprimé : count() ne
            # « rebouchait » pas les trous, ce qui causait des UNIQUE conflicts.
            from django.db.models import Max
            prefix = f"DEV-{year}-"
            last_ref = (
                Devis.objects
                .filter(reference__startswith=prefix)
                .aggregate(m=Max("reference"))
                .get("m")
            )
            if last_ref:
                try:
                    last_n = int(last_ref.split("-")[-1])
                except (ValueError, IndexError):
                    last_n = 0
            else:
                last_n = 0
            next_n = last_n + 1
            # Garde-fou : si par hasard la ref existe quand même (course condition),
            # on incrémente jusqu'à trouver un libre.
            while Devis.objects.filter(reference=f"{prefix}{next_n:04d}").exists():
                next_n += 1
            self.reference = f"{prefix}{next_n:04d}"

        # Tant que le devis est en BROUILLON, le taux de commission suit la
        # formule d'abonnement du prestataire (18 / 13 / 8 %). Il est FIGÉ une
        # fois le devis envoyé (le client ne subit plus de variation).
        if self.statut == Devis.Statut.BROUILLON and self.prestataire_id:
            try:
                from decimal import Decimal as _D
                from .services.wallet_service import _get_effective_commission_rate
                _eff = _get_effective_commission_rate(self.prestataire)
                self.commission_rate = int((_eff * _D("100")).quantize(_D("1")))
            except Exception:
                pass

        def _recompute_split_totals():
            from decimal import ROUND_HALF_UP
            lignes = list(self.lignes.all())
            fourn_brut = sum(
                (l.total for l in lignes if l.type_ligne == LigneDevis.TypeLigne.FOURNITURE),
                Decimal("0"),
            )
            mo_brut = sum(
                (l.total for l in lignes if l.type_ligne != LigneDevis.TypeLigne.FOURNITURE),
                Decimal("0"),
            )
            self.sous_total = fourn_brut + mo_brut
            _remise = max(Decimal("0"), min(Decimal(str(self.remise or 0)), Decimal(str(self.sous_total or 0))))
            # Remise deduite en priorite sur la main d'oeuvre, puis sur les fournitures si besoin
            remise_mo = min(_remise, mo_brut)
            remise_fourn = max(Decimal("0"), _remise - remise_mo)
            self.total_main_oeuvre = max(Decimal("0"), mo_brut - remise_mo)
            self.total_fournitures = max(Decimal("0"), fourn_brut - remise_fourn)

            total_rate = max(Decimal("0"), Decimal(str(self.commission_rate or 18)))
            try:
                cfg_garantie = Decimal(str(getattr(PlatformConfig.get_solo(), "frais_garantie_client_pct", 6) or 6))
            except Exception:
                cfg_garantie = Decimal("6")
            # Split psychologique : ex. 6% client + 12% pro = 18% total (plafonne au taux global)
            garantie_pct = min(total_rate, cfg_garantie) if self.total_main_oeuvre > 0 else min(total_rate, cfg_garantie)
            pro_pct = max(Decimal("0"), total_rate - garantie_pct)
            self.frais_garantie_client_pct = garantie_pct.quantize(Decimal("0.01"))
            self.commission_part_pro_pct = pro_pct.quantize(Decimal("0.01"))

            # Regle d'or : 0 % commission & 0 % frais garantie sur FOURNITURE (Ligne A)
            # Seule Ligne B (total_main_oeuvre) porte la commission BABIFIX.
            self.commission_pro_montant = (
                self.total_main_oeuvre * pro_pct / Decimal("100")
            ).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
            self.frais_garantie_client_montant = (
                self.total_main_oeuvre * garantie_pct / Decimal("100")
            ).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
            self.commission_montant = self.commission_pro_montant + self.frais_garantie_client_montant
            self.total_ttc = self.total_fournitures + self.total_main_oeuvre + self.frais_garantie_client_montant
            # Net prestataire : si quincaillerie directe, l'artisan ne touche que sa main d'oeuvre nette
            fourn_pour_artisan = Decimal("0") if self.fournitures_mode == "QUINCAILLERIE" else self.total_fournitures
            self.net_prestataire = max(Decimal("0"), self.total_main_oeuvre - self.commission_pro_montant + fourn_pour_artisan)

        if self.pk and self.lignes.exists():
            _recompute_split_totals()

        super().save(*args, **kwargs)

        if not self.pk:
            self.pk = self.id
        if self.lignes.exists():
            _recompute_split_totals()
            super().save(
                update_fields=[
                    "sous_total",
                    "total_fournitures",
                    "total_main_oeuvre",
                    "commission_part_pro_pct",
                    "frais_garantie_client_pct",
                    "commission_pro_montant",
                    "frais_garantie_client_montant",
                    "commission_montant",
                    "total_ttc",
                    "net_prestataire",
                ]
            )

    def __str__(self):
        return f"Devis {self.reference} - {self.reservation.title}"


class LigneDevis(models.Model):
    """Ligne de devis (fourniture, main d'œuvre, déplacement)."""

    class TypeLigne(models.TextChoices):
        FOURNITURE = "FOURNITURE", "Fourniture"
        MAIN_OEUVRE = "MAIN_OEUVRE", "Main d'œuvre"
        DEPLACEMENT = "DEPLACEMENT", "Déplacement"
        AUTRE = "AUTRE", "Autre"

    devis = models.ForeignKey(Devis, on_delete=models.CASCADE, related_name="lignes")
    type_ligne = models.CharField(max_length=20, choices=TypeLigne.choices)
    description = models.CharField(max_length=255)
    quantite = models.IntegerField(default=1)
    prix_unitaire = models.DecimalField(max_digits=10, decimal_places=2)
    unite = models.CharField(
        max_length=16,
        blank=True,
        default="",
        help_text="Unité (u, m, m², m³, ml, kg, h, jour, forfait…) : affichage UI",
    )
    marque = models.CharField(
        max_length=80,
        blank=True,
        default="",
        help_text="Marque/référence matériau (optionnel, vue Kanban)",
    )

    @property
    def total(self):
        return self.quantite * self.prix_unitaire

    def __str__(self):
        return f"{self.description} x{self.quantite} = {self.total} francs CFA"


class Abonnement(models.Model):
    """Abonnement mensuel client - pack interventions."""

    class Statut(models.TextChoices):
        ACTIF = "actif", "Actif"
        EXPIRE = "expire", "Expiré"
        ANNULE = "annule", "Annulé"

    client = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="abonnements",
    )
    pack_nom = models.CharField(max_length=50, default="3 interventions")
    pack_interventions = models.IntegerField(default=3)
    interventions_utilisees = models.IntegerField(default=0)
    prix = models.DecimalField(max_digits=10, decimal_places=2)
    date_debut = models.DateField()
    date_fin = models.DateField()
    statut = models.CharField(
        max_length=20, choices=Statut.choices, default=Statut.ACTIF
    )
    created_at = models.DateTimeField(auto_now_add=True)

    @property
    def interventions_restantes(self):
        return max(0, self.pack_interventions - self.interventions_utilisees)

    def peut_reserver(self):
        return self.statut == self.Statut.ACTIF and self.interventions_restantes > 0

    def __str__(self):
        return f"Abonnement {self.client.username} - {self.interventions_restantes}/{self.pack_interventions} restants"


class PlatformRevenue(models.Model):
    """Revenus de la plateforme BABIFIX (commission, abonnements premium, pénalités)."""

    class Source(models.TextChoices):
        COMMISSION = "commission", "Commission prestation"
        PREMIUM = "premium", "Abonnement premium"
        PENALITE = "penalite", "Pénalité"
        AUTRE = "autre", "Autre"

    amount_fcfa = models.DecimalField(max_digits=14, decimal_places=2)
    commission_ht_fcfa = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=0,
        help_text="Part HT de la commission BABIFIX uniquement (hors pieces et main d'oeuvre artisan)",
    )
    tva_taux = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("18.00"))
    tva_collectee_fcfa = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=0,
        help_text="TVA 18 % calculee exclusivement sur la commission BABIFIX",
    )
    reserve_garantie_fcfa = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=0,
        help_text="Dotation 2 % dediee au fonds interne de garantie reprise 7-14j",
    )
    source = models.CharField(max_length=20, choices=Source.choices, default=Source.COMMISSION)
    reference = models.CharField(max_length=100, blank=True, default="")
    description = models.TextField(blank=True, default="")
    payment = models.ForeignKey(
        Payment,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="platform_revenues",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    # Horodatage de remboursement de ce revenu (annulation) : rétabli : utilisé
    # par CancellationService. Null = revenu toujours acquis.
    refunded_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"Revenu {self.source} {self.amount_fcfa} FCFA"


# =============================================================================
# B2B : BABIFIX Pro (syndics, entreprises, agences immobilières)
# Offre multi-sites + facturation mensuelle groupée + commission réduite + SLA
# =============================================================================

class ProAccount(models.Model):
    """Compte professionnel B2B (un syndic / une entreprise gérant plusieurs sites)."""

    class Formule(models.TextChoices):
        TRANQUILLITE = "tranquillite", "Pack Tranquillite (Prepaye)"  # 100 000 F/mois
        STARTER = "starter", "Starter"          # 1-5 sites
        BUSINESS = "business", "Business"        # 5-20 sites
        ENTERPRISE = "enterprise", "Enterprise"  # 20+ sites

    user = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        related_name="babifix_pro_account",
        help_text="Compte de connexion du gestionnaire B2B",
    )
    raison_sociale = models.CharField(max_length=200)
    contact_nom = models.CharField(max_length=120, blank=True, default="")
    contact_telephone = models.CharField(max_length=30, blank=True, default="")
    contact_email = models.EmailField(blank=True, default="")
    formule = models.CharField(
        max_length=20, choices=Formule.choices, default=Formule.TRANQUILLITE
    )
    commission_rate = models.PositiveSmallIntegerField(
        default=10, help_text="Commission B2B en % (Tranquillite 10, Starter 10, Business 8, Enterprise negociee)"
    )
    sla_heures = models.PositiveSmallIntegerField(
        default=4, help_text="Delai d'intervention contractuel en heures (2h a 6h B2B)"
    )
    abonnement_mensuel_fcfa = models.DecimalField(
        max_digits=12, decimal_places=2, default=100000,
        help_text="Forfait mensuel prepaye B2B (defaut Pack Tranquillite 100 000 FCFA/mois)",
    )
    solde_prepaye_fcfa = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=0,
        help_text="Credit prepaye disponible (Wave Business / Virement debut de mois, zero credit 30/60j)",
    )
    mode_paiement = models.CharField(
        max_length=20,
        default="prepaid",
        choices=[("prepaid", "Prepaye strict (0 credit)"), ("bimensuel_prepaye", "Centralise bimensuel")],
    )
    credit_autorise = models.BooleanField(
        default=False,
        help_text="Regle tresorerie B2B : False = zero credit client (30/60j interdit)",
    )
    whatsapp_premium_channel = models.CharField(
        max_length=40,
        blank=True,
        default="",
        help_text="Canal WhatsApp Business Premium dedie au gestionnaire B2B",
    )
    actif = models.BooleanField(default=True, db_index=True)
    jour_facturation = models.PositiveSmallIntegerField(
        default=1, help_text="Jour du mois où la facture groupée est émise (1-28)"
    )
    # Fiscalité DGI Côte d'Ivoire
    compte_contribuable = models.CharField(
        max_length=60,
        blank=True,
        default="",
        help_text="Numero de Compte Contribuable DGI (NCC)",
    )
    rccm = models.CharField(
        max_length=80,
        blank=True,
        default="",
        help_text="Numero RCCM de l'entreprise",
    )
    regime_fiscal = models.CharField(
        max_length=60,
        blank=True,
        default="Reel Normal",
        help_text="Regime fiscal DGI (ex: Reel Normal, Reel Simplifie)",
    )
    centre_impots = models.CharField(
        max_length=120,
        blank=True,
        default="",
        help_text="Centre des Impots de rattachement",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["raison_sociale"]

    def __str__(self):
        return f"{self.raison_sociale} ({self.get_formule_display()})"


class ProSite(models.Model):
    """Site / immeuble géré par un compte B2B."""

    pro_account = models.ForeignKey(
        ProAccount, on_delete=models.CASCADE, related_name="sites"
    )
    nom = models.CharField(max_length=200, help_text="Ex : Résidence Les Palmiers, Bât. A")
    adresse = models.CharField(max_length=500, blank=True, default="")
    commune = models.CharField(max_length=120, blank=True, default="")
    latitude = models.FloatField(null=True, blank=True)
    longitude = models.FloatField(null=True, blank=True)
    contact_sur_site = models.CharField(max_length=120, blank=True, default="")
    telephone_sur_site = models.CharField(max_length=30, blank=True, default="")
    actif = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["pro_account", "nom"]

    def __str__(self):
        return f"{self.nom} · {self.pro_account.raison_sociale}"


class ProInvoice(models.Model):
    """Facture mensuelle groupée d'un compte B2B (interventions + abonnement)."""

    class Statut(models.TextChoices):
        BROUILLON = "brouillon", "Brouillon"
        EMISE = "emise", "Émise"
        PAYEE = "payee", "Payée"

    pro_account = models.ForeignKey(
        ProAccount, on_delete=models.CASCADE, related_name="invoices"
    )
    reference = models.CharField(max_length=40, unique=True, blank=True, default="")
    periode = models.CharField(max_length=7, help_text="Mois facturé, format AAAA-MM")
    nombre_interventions = models.PositiveIntegerField(default=0)
    montant_interventions_fcfa = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    abonnement_fcfa = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    montant_ht_fcfa = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    tva_taux = models.DecimalField(max_digits=5, decimal_places=2, default=18.00, help_text="Taux TVA legal CIV 18%")
    montant_tva_fcfa = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    airsi_taux = models.DecimalField(max_digits=5, decimal_places=2, default=0.00, help_text="Retenue AIRSI si applicable")
    montant_airsi_fcfa = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    mention_dgi = models.CharField(max_length=255, blank=True, default="Facture normalisee assujettie au Code General des Impots de Cote d'Ivoire")
    total_fcfa = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    statut = models.CharField(max_length=20, choices=Statut.choices, default=Statut.BROUILLON)
    detail = models.JSONField(default=list, blank=True, help_text="Lignes : par site / intervention")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        unique_together = ("pro_account", "periode")

    def save(self, *args, **kwargs):
        if not self.reference:
            from django.utils import timezone as _tz
            self.reference = f"PRO-{self.periode}-{self.pro_account_id or 0:04d}"
        super().save(*args, **kwargs)

    def __str__(self):
        return f"Facture {self.reference} · {self.total_fcfa} FCFA"


class MetierPropose(models.Model):
    """Métier proposé par la communauté (clients/prestataires) depuis la vitrine.

    Quand un métier atteint 5 demandes, l'admin est notifié et peut décider de
    l'ajouter en catégorie. Les personnes intéressées sont prévenues par email
    une fois le métier rendu disponible.
    """
    class Statut(models.TextChoices):
        EN_ATTENTE = "en_attente", "En attente"
        DISPONIBLE = "disponible", "Disponible"

    SEUIL = 5  # nombre de demandes déclenchant la notification admin

    nom = models.CharField(max_length=120)
    nom_normalise = models.CharField(max_length=120, db_index=True, unique=True)
    emails = models.JSONField(
        default=list, blank=True,
        help_text="Emails des personnes intéressées (sert au comptage + notification)",
    )
    statut = models.CharField(
        max_length=20, choices=Statut.choices, default=Statut.EN_ATTENTE
    )
    created_at = models.DateTimeField(default=timezone.now)
    disponible_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Métier proposé"
        verbose_name_plural = "Métiers proposés"

    @property
    def votes(self) -> int:
        return len(self.emails or [])

    def __str__(self):
        return f"{self.nom} ({self.votes} demande(s)) · {self.statut}"


class PlatformConfig(models.Model):
    """Réglages plateforme modifiables par l'admin (singleton, pk=1).

    Centralise les taux/seuils/deltas jusque-là codés en dur : commission de
    caution, deltas de fiabilité, activation du gating. On lit toujours via
    `PlatformConfig.get_solo()` qui crée la ligne au besoin (défauts = valeurs
    historiques → aucun changement de comportement tant qu'on ne touche à rien).
    """

    # Commission de visite (Phase 3) : % prélevé sur la caution.
    # DEPRECATED (Phase 5) : on ne prélève plus de % sur la caution ; le transport
    # revient à 100 % au prestataire et BABIFIX prend un frais fixe (ci-dessous).
    # Champ conservé pour compat / anciennes réservations.
    caution_commission_pct = models.PositiveSmallIntegerField(
        default=12,
        help_text="[Déprécié] Commission BABIFIX sur la caution de visite (%).",
    )

    # Frais fixe de mise en relation (Phase 5) : payé par le CLIENT à la visite,
    # 100 % BABIFIX. Remplace la commission prise sur la caution : le transport
    # revient désormais intégralement au prestataire.
    frais_mise_en_relation_fcfa = models.PositiveIntegerField(
        default=500,
        help_text="Frais fixe de mise en relation payé par le client à la visite (FCFA). Défaut 500.",
    )

    # Gating du score de fiabilité (Phase 4) : désactivé par défaut (permissif).
    fiabilite_gating_actif = models.BooleanField(
        default=False,
        help_text="Si activé, un score de fiabilité bas a des conséquences "
                  "(prestataire déprioritisé, client en prépaiement).",
    )
    fiabilite_seuil = models.PositiveSmallIntegerField(
        default=40,
        help_text="Sous ce score, les conséquences s'appliquent (si gating actif).",
    )

    # Deltas de fiabilité (signés). Positifs = bonus, négatifs = malus.
    delta_completion_presta = models.IntegerField(default=2)
    delta_completion_client = models.IntegerField(default=1)
    delta_client_annulation_suspecte = models.IntegerField(default=-8)
    delta_client_annulation_tardive = models.IntegerField(default=-4)
    delta_presta_noshow = models.IntegerField(default=-12)
    delta_presta_annulation_tardive = models.IntegerField(default=-8)
    # Radar anti-fuite (Phase 5) : malus prestataire quand une visite est jugée
    # suspecte (caution payée, adresse débloquée, mais aucun devis → probable
    # arrangement hors plateforme).
    delta_presta_visite_suspecte = models.IntegerField(default=-10)
    # Nombre de jours sans devis après caution payée avant de considérer la
    # visite comme « à risque » dans le radar admin.
    radar_visite_sans_devis_jours = models.PositiveSmallIntegerField(default=3)

    # Suspension AUTOMATIQUE (Phase 5) : quand la fiabilité s'effondre ou que les
    # visites suspectes s'accumulent, le compte prestataire est suspendu (login
    # bloqué + plus de demandes). Réactivation = manuelle par l'admin.
    auto_suspension_actif = models.BooleanField(default=True)
    suspension_score_seuil = models.PositiveSmallIntegerField(
        default=20,
        help_text="Score de fiabilité sous lequel le compte est suspendu automatiquement.",
    )
    suspension_visites_suspectes = models.PositiveSmallIntegerField(
        default=3,
        help_text="Nombre de visites suspectes qui déclenche la suspension automatique.",
    )
    probation_missions_requises = models.PositiveSmallIntegerField(
        default=5,
        help_text="Nombre de missions validees requises avant fin de periode probatoire.",
    )
    suspension_note_moyenne_seuil = models.FloatField(
        default=2.8,
        help_text="Note moyenne critique sous laquelle le prestataire est suspendu automatiquement.",
    )
    suspension_note_min_avis = models.PositiveSmallIntegerField(
        default=3,
        help_text="Nombre minimum d'avis avant suspension automatique sur note critique.",
    )
    guarantee_reserve_pct = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=Decimal("2.00"),
        help_text="Pourcentage affecte au fonds interne de garantie reprise (2 %).",
    )
    tva_commission_pct = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=Decimal("18.00"),
        help_text="TVA 18 % applicable exclusivement sur la commission BABIFIX.",
    )
    frais_garantie_client_pct = models.PositiveSmallIntegerField(
        default=6,
        help_text="Part Frais de garantie factures au client sur la main d'oeuvre (ex: 6 %).",
    )
    gps_blur_min_m = models.PositiveSmallIntegerField(default=300)
    gps_blur_max_m = models.PositiveSmallIntegerField(default=500)

    # ── Synchronisation économique & applicative dynamique (Paramètres -> Apps & Vitrine) ──
    base_commission_pct = models.PositiveSmallIntegerField(
        default=18,
        help_text="Taux de commission Standard (%) appliqué hors réduction palier/volume.",
    )
    commission_floor_pct = models.PositiveSmallIntegerField(
        default=5,
        help_text="Plancher minimal de commission (%) après cumul des remises.",
    )
    silver_commission_reduction = models.PositiveSmallIntegerField(default=5)
    gold_commission_reduction = models.PositiveSmallIntegerField(default=10)
    silver_price_fcfa = models.PositiveIntegerField(default=7500)
    gold_price_fcfa = models.PositiveIntegerField(default=15000)
    standard_max_devis = models.PositiveSmallIntegerField(default=5)
    silver_max_devis = models.PositiveSmallIntegerField(default=15)
    silver_visibility_boost_pct = models.PositiveSmallIntegerField(default=30)
    gold_visibility_boost_pct = models.PositiveSmallIntegerField(default=60)
    min_withdrawal_fcfa = models.PositiveIntegerField(default=1000)
    daily_withdrawal_cap_fcfa = models.PositiveIntegerField(default=500000)
    urgency_surcharge_pct = models.PositiveSmallIntegerField(default=20)
    sos_day_fee_fcfa = models.PositiveIntegerField(
        default=1500,
        help_text="Forfait deplacement express SOS de jour (06h-20h), deductible du devis (FCFA).",
    )
    sos_night_fee_fcfa = models.PositiveIntegerField(
        default=2500,
        help_text="Forfait astreinte SOS nuit (20h-06h) et dimanche, deductible du devis (FCFA).",
    )
    sos_radius_km = models.PositiveSmallIntegerField(
        default=7,
        help_text="Rayon geographique du Radar SOS par secteur (km).",
    )
    sos_ttl_seconds = models.PositiveIntegerField(
        default=300,
        help_text="Duree d attente active du radar SOS client (secondes).",
    )
    sos_night_start_hour = models.PositiveSmallIntegerField(default=20)
    sos_night_end_hour = models.PositiveSmallIntegerField(default=6)
    escrow_auto_confirm_hours = models.PositiveSmallIntegerField(default=48)
    allow_cash_payments = models.BooleanField(default=True)
    allow_mobile_money_payments = models.BooleanField(default=True)
    enabled_operators_csv = models.CharField(
        max_length=120,
        default="wave,orange,mtn,moov",
        help_text="Codes opérateurs actifs séparés par des virgules.",
    )
    require_kyc_for_visibility = models.BooleanField(default=True)
    require_supervisor_interview = models.BooleanField(default=False)
    matching_radius_km = models.PositiveSmallIntegerField(default=25)
    support_phone = models.CharField(max_length=32, blank=True, default="+225 07 00 00 00 00")
    support_whatsapp = models.CharField(max_length=32, blank=True, default="+225 07 00 00 00 00")

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Configuration plateforme"
        verbose_name_plural = "Configuration plateforme"

    def __str__(self):
        return "Configuration plateforme BABIFIX"

    def save(self, *args, **kwargs):
        self.pk = 1  # force le singleton
        super().save(*args, **kwargs)

    @classmethod
    def get_solo(cls) -> "PlatformConfig":
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class SystemEventLog(models.Model):
    """Journal technique centralise : erreurs exactes, latences, crashs mobile et vitrine."""

    SOURCE_CHOICES = [
        ("backend", "Backend API / Admin"),
        ("vitrine", "Site Vitrine"),
        ("mobile_client", "App Client Flutter"),
        ("mobile_pro", "App Prestataire Flutter"),
        ("websocket", "WebSocket Realtime"),
    ]
    LEVEL_CHOICES = [
        ("critical", "Critique"),
        ("error", "Erreur"),
        ("slow", "Latence elevee"),
        ("warning", "Avertissement"),
    ]

    source = models.CharField(max_length=24, choices=SOURCE_CHOICES, default="backend", db_index=True)
    level = models.CharField(max_length=16, choices=LEVEL_CHOICES, default="error", db_index=True)
    request_id = models.CharField(max_length=48, blank=True, default="", db_index=True)
    endpoint = models.CharField(max_length=255, blank=True, default="", db_index=True)
    method = models.CharField(max_length=12, blank=True, default="")
    status_code = models.PositiveSmallIntegerField(null=True, blank=True, db_index=True)
    duration_ms = models.FloatField(null=True, blank=True, db_index=True)
    ram_mb = models.FloatField(null=True, blank=True)

    user_id = models.IntegerField(null=True, blank=True, db_index=True)
    user_label = models.CharField(max_length=120, blank=True, default="")
    client_ip = models.CharField(max_length=64, blank=True, default="")
    user_agent = models.CharField(max_length=240, blank=True, default="")

    exception_type = models.CharField(max_length=120, blank=True, default="")
    source_file = models.CharField(max_length=255, blank=True, default="")
    source_line = models.PositiveIntegerField(null=True, blank=True)
    message = models.TextField(blank=True, default="")
    traceback_text = models.TextField(blank=True, default="")
    payload_redacted = models.TextField(blank=True, default="")
    app_version = models.CharField(max_length=48, blank=True, default="")

    fingerprint = models.CharField(max_length=64, blank=True, default="", db_index=True)
    occurrence_count = models.PositiveIntegerField(default=1)
    resolved = models.BooleanField(default=False, db_index=True)
    resolved_by = models.CharField(max_length=120, blank=True, default="")
    resolved_at = models.DateTimeField(null=True, blank=True)
    last_seen_at = models.DateTimeField(auto_now_add=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-last_seen_at", "-id"]
        verbose_name = "Journal technique systeme"
        verbose_name_plural = "Journaux techniques systeme"
        indexes = [
            models.Index(fields=["resolved", "-last_seen_at"]),
            models.Index(fields=["source", "level", "-last_seen_at"]),
        ]

    def __str__(self):
        return f"[{self.source}/{self.level}] {self.endpoint or self.exception_type} (x{self.occurrence_count})"


class GuaranteeReserveEntry(models.Model):
    """Grand livre interne de la reserve de garantie 2 % (reprises gratuites 7-14j)."""

    class EntryType(models.TextChoices):
        CREDIT = "credit", "Dotation 2 % sur mission"
        DEBIT = "debit", "Prise en charge reprise garantie"

    entry_type = models.CharField(max_length=16, choices=EntryType.choices, default=EntryType.CREDIT)
    amount_fcfa = models.DecimalField(max_digits=12, decimal_places=2)
    reservation = models.ForeignKey(
        Reservation, on_delete=models.SET_NULL, null=True, blank=True, related_name="guarantee_entries"
    )
    platform_revenue = models.ForeignKey(
        PlatformRevenue, on_delete=models.SET_NULL, null=True, blank=True, related_name="guarantee_entries"
    )
    reference = models.CharField(max_length=100, blank=True, default="", db_index=True)
    note = models.CharField(max_length=255, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"Reserve {self.entry_type} {self.amount_fcfa} FCFA ({self.reference})"


class HardwarePartner(models.Model):
    """Quincaillerie partenaire conventionnee (versement direct Ligne A sans especes artisan)."""

    nom = models.CharField(max_length=160)
    commune = models.CharField(max_length=80, blank=True, default="")
    adresse = models.CharField(max_length=255, blank=True, default="")
    telephone = models.CharField(max_length=32, blank=True, default="")
    convention_ref = models.CharField(max_length=80, blank=True, default="")
    remise_volume_pct = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("0.00"))
    mobile_money_phone = models.CharField(max_length=32, blank=True, default="")
    mobile_money_operator = models.CharField(max_length=20, blank=True, default="wave")
    garantie_pieces_origine = models.BooleanField(default=True)
    actif = models.BooleanField(default=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["nom"]

    def __str__(self):
        return f"{self.nom} ({self.commune})"


class HardwareDisbursement(models.Model):
    """Versement direct des fournitures Ligne A a une quincaillerie partenaire (0 % commission)."""

    class Statut(models.TextChoices):
        PENDING = "pending", "En attente facture"
        PAID = "paid", "Verse au fournisseur"
        CANCELLED = "cancelled", "Annule"

    partner = models.ForeignKey(
        HardwarePartner, on_delete=models.PROTECT, related_name="disbursements"
    )
    reservation = models.ForeignKey(
        Reservation, on_delete=models.CASCADE, related_name="hardware_disbursements"
    )
    devis = models.ForeignKey(
        Devis, on_delete=models.SET_NULL, null=True, blank=True, related_name="hardware_disbursements"
    )
    amount_fcfa = models.DecimalField(max_digits=12, decimal_places=2)
    facture_url = models.CharField(max_length=500, blank=True, default="")
    facture_ref = models.CharField(max_length=80, blank=True, default="")
    statut = models.CharField(max_length=20, choices=Statut.choices, default=Statut.PENDING)
    paid_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class DeferredDemand(models.Model):
    """Capture des besoins clients hors rayon strict 20-25 km pour ouverture de zone."""

    client_user = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="deferred_demands"
    )
    category = models.ForeignKey(
        Category, on_delete=models.SET_NULL, null=True, blank=True, related_name="deferred_demands"
    )
    ville = models.CharField(max_length=100, blank=True, default="")
    commune = models.CharField(max_length=120, blank=True, default="")
    latitude = models.FloatField(null=True, blank=True)
    longitude = models.FloatField(null=True, blank=True)
    distance_min_km = models.FloatField(null=True, blank=True)
    description = models.TextField(blank=True, default="")
    contact_phone = models.CharField(max_length=32, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    notified_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]


class ProPrepaidTransaction(models.Model):
    """Mouvements du credit prepaye B2B (rechargement debut de mois / deduction auto intervention)."""

    class TxType(models.TextChoices):
        TOPUP = "topup", "Rechargement prepaye"
        DEBIT = "debit", "Deduction intervention B2B"
        REFUND = "refund", "Avoir / Ajustement"

    pro_account = models.ForeignKey(
        ProAccount, on_delete=models.CASCADE, related_name="prepaid_transactions"
    )
    tx_type = models.CharField(max_length=16, choices=TxType.choices)
    amount_fcfa = models.DecimalField(max_digits=14, decimal_places=2)
    reference = models.CharField(max_length=100, blank=True, default="", db_index=True)
    description = models.CharField(max_length=255, blank=True, default="")
    reservation = models.ForeignKey(
        Reservation, on_delete=models.SET_NULL, null=True, blank=True, related_name="pro_prepaid_txs"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
