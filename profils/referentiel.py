import re
import unicodedata

DOMAINES = {
    "Génie logiciel": ["genie logiciel", "developpement logiciel", "java", "spring", "c#", ".net", "uml", "scrum", "agile", "git", "tests unitaires", "architecture logicielle"],
    "Développement web": ["html", "css", "javascript", "typescript", "react", "angular", "vue", "django", "flask", "php", "laravel", "symfony", "node.js", "express", "next.js", "tailwind", "bootstrap", "web"],
    "Développement mobile": ["android", "kotlin", "swift", "flutter", "dart", "react native", "ios", "mobile"],
    "Intelligence artificielle": ["intelligence artificielle", "machine learning", "deep learning", "tensorflow", "pytorch", "keras", "scikit-learn", "nlp", "llm", "computer vision", "vision par ordinateur", "reseaux de neurones", "ia"],
    "Science des données": ["data science", "science des donnees", "pandas", "numpy", "matplotlib", "power bi", "tableau", "statistiques", "analyse de donnees", "data analysis", "big data", "spark", "hadoop", "sql", "etl"],
    "Cybersécurité": ["cybersecurite", "securite informatique", "pentest", "kali", "wireshark", "cryptographie", "soc", "siem", "owasp", "securite"],
    "Réseaux et télécoms": ["reseaux", "cisco", "ccna", "tcp/ip", "routage", "telecom", "telecommunications", "voip", "5g", "wifi"],
    "Cloud et DevOps": ["docker", "kubernetes", "aws", "azure", "gcp", "google cloud", "devops", "ci/cd", "jenkins", "terraform", "ansible", "linux", "cloud", "github actions"],
    "Bases de données": ["oracle", "pl/sql", "mysql", "postgresql", "mongodb", "sql server", "redis", "base de donnees", "nosql"],
    "Systèmes embarqués et IoT": ["arduino", "raspberry", "iot", "systemes embarques", "microcontroleur", "stm32", "c embarque", "fpga", "vhdl", "robotique"],
    "Design UX/UI": ["ux", "ui", "figma", "adobe xd", "design", "maquettes", "prototypage", "photoshop", "illustrator", "ergonomie"],
    "Gestion de projet": ["gestion de projet", "project management", "jira", "trello", "pmp", "planification", "product owner", "scrum master"],
    "Marketing digital": ["marketing", "seo", "sem", "reseaux sociaux", "community management", "google analytics", "communication digitale", "content marketing"],
    "Finance et comptabilité": ["finance", "comptabilite", "audit", "controle de gestion", "fiscalite", "banque", "excel avance"],
    "Ressources humaines": ["ressources humaines", "recrutement", "paie", "gestion des talents", "rh"],
    "Entrepreneuriat": ["entrepreneuriat", "startup", "business plan", "innovation", "pitch"],
}

COMPETENCES_TECHNIQUES = [
    "Python", "Java", "C", "C++", "C#", "JavaScript", "TypeScript", "PHP", "Kotlin", "Swift", "Dart", "Go", "Rust", "R",
    "MATLAB", "HTML", "CSS", "SQL", "PL/SQL", "Bash", "Django", "Flask", "FastAPI", "Spring", "Spring Boot", "Laravel",
    "Symfony", "React", "Angular", "Vue.js", "Node.js", "Express", "Next.js", "Flutter", "React Native", "Android",
    "Bootstrap", "Tailwind", "jQuery", "Oracle", "MySQL", "PostgreSQL", "MongoDB", "SQLite", "Redis", "Firebase",
    "Docker", "Kubernetes", "Git", "GitHub", "GitLab", "Jenkins", "Linux", "AWS", "Azure", "Google Cloud", "Terraform",
    "Ansible", "TensorFlow", "PyTorch", "Keras", "Scikit-learn", "Pandas", "NumPy", "Matplotlib", "OpenCV", "NLP",
    "Machine Learning", "Deep Learning", "Power BI", "Tableau", "Excel", "Figma", "Adobe XD", "Photoshop", "Illustrator",
    "UML", "Scrum", "Jira", "Arduino", "Raspberry Pi", "Cisco", "Wireshark", "Selenium", "Postman", "REST", "GraphQL",
    "Spark", "Hadoop", "Unity", "WordPress", "SEO",
]

COMPETENCES_PERSONNELLES = [
    "Communication", "Travail en équipe", "Leadership", "Autonomie", "Créativité", "Rigueur", "Adaptabilité",
    "Esprit d'analyse", "Gestion du temps", "Résolution de problèmes", "Organisation", "Curiosité", "Esprit critique",
    "Prise d'initiative", "Gestion du stress", "Sens des responsabilités", "Prise de parole", "Négociation", "Empathie",
    "Persévérance",
]

TYPES_EXPERIENCE = [
    ("STAGE", "Stage"),
    ("EMPLOI", "Emploi"),
    ("ALTERNANCE", "Alternance"),
    ("FREELANCE", "Freelance"),
    ("BENEVOLAT", "Bénévolat"),
    ("AUTRE", "Autre"),
]


def normaliser(texte):
    texte = unicodedata.normalize("NFKD", str(texte or "")).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"\s+", " ", texte.lower()).strip()


def contient(texte_normalise, terme):
    terme = normaliser(terme)
    if not terme:
        return False
    motif = r"(?<![a-z0-9+#])" + re.escape(terme) + r"(?![a-z0-9+#])"
    return re.search(motif, texte_normalise) is not None


def domaines_detectes(texte, limite=3, titre=""):
    texte, titre = normaliser(texte), normaliser(titre)
    scores = []
    for domaine, mots in DOMAINES.items():
        score = sum(1 for mot in mots if contient(texte, mot))
        if contient(texte, domaine):
            score += 2
        if titre and (contient(titre, domaine) or any(contient(titre, mot) for mot in mots)):
            score += 5
        if score:
            scores.append((score, domaine))
    scores.sort(key=lambda s: (-s[0], list(DOMAINES).index(s[1])))
    return [domaine for _, domaine in scores[:limite]]
