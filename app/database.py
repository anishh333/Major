"""
HYBO-CityInsideOut: Hybrid Database & Storage Adapter
Integrates Supabase PostgreSQL & pgvector with resilient local persistent fallback.
Never stores large files inside SQL rows; files go to Supabase Storage / local storage directory.
"""

import os
import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Dict, Any, Optional
import httpx

from app.config import DEMO_ACCOUNTS, settings
from app.models import UserRole, UserStatus, DocAccessLevel, IngestionStatus

DB_PATH = settings.DATA_DIR / "hybo.db"
STORAGE_DOCS_DIR = settings.STORAGE_DIR / "documents"
STORAGE_DOCS_DIR.mkdir(parents=True, exist_ok=True)


class DatabaseAdapter:
    def __init__(self):
        self.use_supabase = bool(settings.SUPABASE_URL and settings.SUPABASE_SERVICE_ROLE_KEY)
        self.init_local_db()
        self.seed_defaults()

    def get_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(DB_PATH))
        conn.row_factory = sqlite3.Row
        return conn

    def init_local_db(self):
        """Initialize local SQLite tables matching the Supabase schema for seamless local execution."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            
            cursor.execute("BEGIN IMMEDIATE")

            # Profiles
            cursor.execute("""
            CREATE TABLE IF NOT EXISTS profiles (
                id TEXT PRIMARY KEY,
                email TEXT UNIQUE NOT NULL,
                hashed_password TEXT NOT NULL,
                full_name TEXT NOT NULL,
                phone TEXT,
                role TEXT NOT NULL DEFAULT 'CITIZEN',
                department TEXT,
                district TEXT DEFAULT 'Hyderabad',
                gov_employee_id TEXT,
                designation TEXT,
                status TEXT NOT NULL DEFAULT 'active',
                is_otp_verified INTEGER DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """)

            cursor.execute("""
            CREATE TABLE IF NOT EXISTS civicconnect_complaints (
                id TEXT PRIMARY KEY NOT NULL,
                owner_profile_id TEXT NOT NULL REFERENCES profiles(id),
                description TEXT NOT NULL,
                locality TEXT,
                city TEXT,
                state TEXT,
                status TEXT NOT NULL DEFAULT 'draft' CHECK (status = 'draft'),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """)
            cursor.execute("""
            CREATE INDEX IF NOT EXISTS civicconnect_owner_updated
            ON civicconnect_complaints (owner_profile_id, updated_at DESC, id)
            """)

            columns = {row[1] for row in cursor.execute("PRAGMA table_info(civicconnect_complaints)")}
            for column in (
                "district_context", "water_json", "water_reviewed_at", "electricity_json", "electricity_reviewed_at",
                "roads_json", "roads_reviewed_at", "streetlights_json", "streetlights_reviewed_at",
                "garbage_json", "garbage_reviewed_at", "drainage_json", "drainage_reviewed_at",
            ):
                if column not in columns:
                    cursor.execute(f"ALTER TABLE civicconnect_complaints ADD COLUMN {column} TEXT")

            # OTP verifications
            cursor.execute("""
            CREATE TABLE IF NOT EXISTS otp_verifications (
                id TEXT PRIMARY KEY,
                email TEXT NOT NULL,
                otp_hash TEXT NOT NULL,
                purpose TEXT NOT NULL DEFAULT 'registration',
                attempts INTEGER DEFAULT 0,
                expires_at TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            """)

            # Telangana Districts (33 Districts with Administrative Metadata)
            cursor.execute("""
            CREATE TABLE IF NOT EXISTS telangana_districts (
                district_id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT UNIQUE NOT NULL,
                headquarters TEXT NOT NULL,
                zone TEXT,
                helpline_number TEXT,
                portal_url TEXT,
                district_no INTEGER,
                collector_name TEXT,
                mandals_count INTEGER,
                population TEXT,
                area_sq_km TEXT,
                description TEXT,
                collector_phone TEXT,
                collector_email TEXT,
                additional_collector_name TEXT,
                additional_collector_desig TEXT,
                additional_collector_phone TEXT,
                additional_collector_email TEXT,
                police_chief_name TEXT,
                police_chief_desig TEXT,
                police_chief_phone TEXT,
                police_chief_email TEXT
            );
            """)

            # Ensure columns exist if table was previously created with fewer columns
            cursor.execute("PRAGMA table_info(telangana_districts)")
            existing_cols = [col[1] for col in cursor.fetchall()]
            for col_name, col_type in [
                ("district_no", "INTEGER"),
                ("collector_name", "TEXT"),
                ("mandals_count", "INTEGER"),
                ("population", "TEXT"),
                ("area_sq_km", "TEXT"),
                ("description", "TEXT"),
                ("collector_phone", "TEXT"),
                ("collector_email", "TEXT"),
                ("additional_collector_name", "TEXT"),
                ("additional_collector_desig", "TEXT"),
                ("additional_collector_phone", "TEXT"),
                ("additional_collector_email", "TEXT"),
                ("police_chief_name", "TEXT"),
                ("police_chief_desig", "TEXT"),
                ("police_chief_phone", "TEXT"),
                ("police_chief_email", "TEXT")
            ]:
                if col_name not in existing_cols:
                    cursor.execute(f"ALTER TABLE telangana_districts ADD COLUMN {col_name} {col_type}")


            # Government Departments
            cursor.execute("""
            CREATE TABLE IF NOT EXISTS government_departments (
                dept_id INTEGER PRIMARY KEY AUTOINCREMENT,
                code TEXT UNIQUE NOT NULL,
                name TEXT NOT NULL,
                category TEXT NOT NULL,
                official_portal TEXT,
                toll_free_number TEXT,
                head_office_address TEXT
            );
            """)

            # Telangana Transport Department RTO / District Vehicle Codes (TG Series)
            cursor.execute("""
            CREATE TABLE IF NOT EXISTS transport_rto_offices (
                rto_id INTEGER PRIMARY KEY AUTOINCREMENT,
                rto_code TEXT UNIQUE NOT NULL,
                district_name TEXT NOT NULL,
                office_name TEXT NOT NULL,
                zone TEXT,
                helpline TEXT,
                portal_url TEXT
            );
            """)

            # Documents Metadata (Raw files in Storage, not DB rows)
            cursor.execute("""
            CREATE TABLE IF NOT EXISTS documents (
                document_id TEXT PRIMARY KEY,
                filename TEXT NOT NULL,
                file_type TEXT NOT NULL,
                department TEXT NOT NULL,
                district TEXT NOT NULL,
                category TEXT NOT NULL,
                source TEXT NOT NULL,
                source_url TEXT,
                access_level TEXT NOT NULL,
                required_role TEXT NOT NULL,
                storage_path TEXT,
                file_size_bytes INTEGER DEFAULT 0,
                version TEXT DEFAULT '1.0',
                processing_status TEXT DEFAULT 'pending',
                error_message TEXT,
                uploaded_by TEXT,
                uploaded_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """)

            # Document Chunks with Vector Embeddings
            cursor.execute("""
            CREATE TABLE IF NOT EXISTS document_chunks (
                chunk_id TEXT PRIMARY KEY,
                document_id TEXT NOT NULL,
                chunk_index INTEGER NOT NULL,
                chunk_content TEXT NOT NULL,
                token_count INTEGER DEFAULT 0,
                embedding_json TEXT,
                metadata_json TEXT,
                created_at TEXT NOT NULL,
                FOREIGN KEY (document_id) REFERENCES documents (document_id) ON DELETE CASCADE
            );
            """)

            # Chat Sessions & Messages
            cursor.execute("""
            CREATE TABLE IF NOT EXISTS chat_sessions (
                session_id TEXT PRIMARY KEY,
                user_id TEXT,
                title TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """)

            cursor.execute("""
            CREATE TABLE IF NOT EXISTS chat_messages (
                message_id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL,
                sender TEXT NOT NULL,
                content TEXT NOT NULL,
                language TEXT DEFAULT 'en',
                original_language TEXT DEFAULT 'en',
                sources_json TEXT DEFAULT '[]',
                is_telangana_scope INTEGER DEFAULT 1,
                response_type TEXT DEFAULT 'informational',
                created_at TEXT NOT NULL,
                FOREIGN KEY (session_id) REFERENCES chat_sessions (session_id) ON DELETE CASCADE
            );
            """)

            # Message translations cache (preserves canonical message while caching translations)
            cursor.execute("""
            CREATE TABLE IF NOT EXISTS message_translations (
                id TEXT PRIMARY KEY,
                message_id TEXT NOT NULL,
                language TEXT NOT NULL,
                translated_content TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(message_id, language)
            );
            """)

            # Audit Logs
            cursor.execute("""
            CREATE TABLE IF NOT EXISTS audit_logs (
                log_id TEXT PRIMARY KEY,
                user_id TEXT,
                user_role TEXT NOT NULL,
                action TEXT NOT NULL,
                resource_type TEXT NOT NULL,
                resource_id TEXT,
                ip_address TEXT,
                status TEXT NOT NULL,
                details_json TEXT DEFAULT '{}',
                created_at TEXT NOT NULL
            );
            """)

            # Human-in-the-Loop Department Operational Advisories
            cursor.execute("""
            CREATE TABLE IF NOT EXISTS official_advisories (
                id TEXT PRIMARY KEY,
                department TEXT NOT NULL,
                district TEXT NOT NULL,
                category TEXT NOT NULL,
                title TEXT NOT NULL,
                advisory_text TEXT NOT NULL,
                sop_citations_json TEXT DEFAULT '[]',
                severity TEXT DEFAULT 'normal',
                status TEXT NOT NULL DEFAULT 'pending_approval',
                version INTEGER NOT NULL DEFAULT 1,
                created_by TEXT NOT NULL,
                reviewed_by TEXT,
                decision_note TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                published_at TEXT
            );
            """)

            conn.commit()

    def seed_defaults(self):
        """Seed Telangana districts, departments, and initial test accounts."""
        from app.auth import hash_password

        with self.get_connection() as conn:
            cursor = conn.cursor()

            # Seed or Update Telangana Districts (33 Districts with complete administrative metadata and live official contacts)
            districts_data = [
                (1, 'Adilabad', 'Adilabad', 'Kaleshwaram Zone', '08732-227402', 'https://adilabad.telangana.gov.in', 1, 'Sri. Rajarshi Shah, IAS', 18, '708,972', '4,153 km²', 'Gateway district of northern Telangana, known for its rich teak forests, cotton markets, and Kuntala and Pochera waterfalls.', '08732-227402', 'collector_adbd@telangana.gov.in', 'Smt. Shyamala Devi', 'Additional Collector', '9492422444', 'jc_adbd@telangana.gov.in', 'Sri. Akhil Mahajan, I.P.S', 'Superintendent of Police', None, 'sp@add.tspolice.gov.in'),
                (2, 'Bhadradri Kothagudem', 'Kothagudem', 'Basara Zone', '08732-226203', 'https://bhadradri.telangana.gov.in', 2, 'Sri Ankit, IAS', 23, '1,069,261', '7,483 km²', 'Largest district in Telangana by geographical area, featuring the temple town of Bhadrachalam on Godavari and Singareni coal reserves.', '08732-226203', 'collector-bdd@telangana.gov.in', 'Sri .D. Venu Gopal', 'Additional Collector(Revenue)', None, 'jc-bdd@telangana.gov.in', 'Sri Birudaraju Rohith Raju, IPS RR', 'Superintendent of Police', '08744-243666', 'sp@kgm.tspolice.gov.in'),
                (3, 'Hanumakonda', 'Hanumakonda', 'Kakatiya Zone', '0870-2511777', 'https://hanumakonda.telangana.gov.in', 3, 'Ms. Chahat Bajpai, IAS', 14, '1,080,858', '1,309 km²', 'Historic cultural capital of Kakatiyas, home to the Thousand Pillar Temple, NIT Warangal, and premier educational centers.', '0870-2511777', 'collector_wgl@telangana.gov.in', 'Sri. Nidagugommula Ravi', 'Additional Collector (Revenue)', '0870-2510888', 'Jc_wgl@telangana.gov.in', 'N. Swetha, IPS', 'Commissioner of Police', None, 'cp-warangal@tspolice.gov.in'),
                (4, 'Hyderabad', 'Hyderabad', 'Charminar Zone', '040-23202833', 'https://hyderabad.telangana.gov.in', 4, 'Ms. Priyanka Ala, IAS', 16, '3,943,323', '217 km²', 'Capital metropolis of Telangana, global IT & pharma hub (HITEC City, Genome Valley), and seat of the State Government.', '040-23202833', 'collector_hyd@telangana.gov.in', 'Sri KADHIRAVAN PALANI, IAS', 'Additional Collector (Revenue)', '040-23201575', 'jc_hyd@telangana.gov.in', 'Sri V.C. Sajjanar, I.P.S', 'Commissioner of Police', '040-23261666', 'cp@hyd.tspolice.gov.in'),
                (5, 'Jagtial', 'Jagtial', 'Kaleshwaram Zone', '08724-222204', 'https://jagtial.telangana.gov.in', 5, 'Sri Budumajji Satya Prasad, IAS', 18, '985,417', '2,419 km²', 'Renowned agricultural and mango-producing center in northern Telangana, featuring the star-shaped Jagtial Fort and Dharmapuri temple.', '08724-222204', 'collector-jgtl@telangana.gov.in', 'Smt. B.S. Latha', 'Additional Collector (Revenue)', '08724-222205', None, 'Sri Ashok Kumar, IPS', 'Superintendent of Police', '08724-222133', 'sp@jgl.tspolice.gov.in'),
                (6, 'Jangaon', 'Jangaon', 'Kakatiya Zone', '08716-222018', 'https://jangaon.telangana.gov.in', 6, 'Sri Sandeep Kumar Jha, IAS', 12, '566,376', '2,188 km²', 'Strategic central district connecting Hyderabad and Warangal, famed for Kolanupaka Jain Temple and Pembarthi brass metal handicrafts.', '08716-222018', 'collector-jgn@telangana.gov.in', 'Sri. P. Ben Shalom', 'Additional Collector (Revenue)', '9121306663', 'aclbjangaon@gmail.com', None, None, None, None),
                (7, 'Jayashankar Bhupalpally', 'Bhupalpally', 'Basara Zone', '7995088365', 'https://jayashankar.telangana.gov.in', 7, 'Sri Rahul Sharma, IAS', 11, '416,763', '2,293 km²', 'Named after Telangana ideologue Prof. Jayashankar, rich in coal mining and featuring the UNESCO World Heritage site Ramappa Temple.', '7995088365', 'collector-jsk@telangana.gov.in', 'P. Ashok Kumar', 'Additional Collector(Revenue)', None, 'jc-jsk@telangana.gov.in', 'Sri Sirisetti Sankeerth, IPS', 'Superintendent of Police', '08713-222380', 'sp@bhp.tspolice.gov.in'),
                (8, 'Jogulamba Gadwal', 'Gadwal', 'Jogulamba Zone', '08546-272024', 'https://gadwal.telangana.gov.in', 8, 'Sri Rizwanbasha Shaik, IAS', 12, '609,990', '2,928 km²', 'Southern gateway district between Krishna and Tungabhadra rivers, famous for the 5th Shakti Peetham Jogulamba Temple and Gadwal handloom sarees.', '08546-272024', 'collector-gdwl@telangana.gov.in', 'Sri CH. Madhu Mohan', 'Additional Collector (Revenue)', None, 'jc-gdwl@telangana.gov.in', 'Sri T. Srinivasa Rao, IPS', 'Superintendent of Police', '08546-273000/01', 'spjlmb@jlmb.tspolice.gov.in'),
                (9, 'Kamareddy', 'Kamareddy', 'Basara Zone', '8468220252', 'https://kamareddy.telangana.gov.in', 9, 'Sri Ashish Sangwan, IAS', 22, '972,625', '3,652 km²', 'Vibrant agro-industrial district famous for sugar mills, the Nizam Sagar irrigation project, and the historic Domakonda Fort.', '8468220252', 'collector-kmr@telangana.gov.in', 'Sri V. Victor', 'Additional Collector-Revenue', None, 'aclbkmr@gmail.com', 'Sri M. Rajesh Chandra, IPS.,', 'Superintendent of Police', None, 'sp@kmr.tspolice.gov.in'),
                (10, 'Karimnagar', 'Karimnagar', 'Kaleshwaram Zone', '0878-2265206', 'https://karimnagar.telangana.gov.in', 10, 'Ms. Chitra Mishra, IAS', 16, '1,005,711', '2,128 km²', 'Major commercial and educational hub on Lower Manair Dam, known for Silver Filigree (Tarkashi) craft and vibrant agro-markets.', '0878-2265206', 'collector_krmn@telangana.gov.in', 'Ms. Ashwini Tanaji Wakade, IAS', 'Additional Collector (Local Bodies)', '0878-2240749', None, 'Sri Gaush Alam I.P.S.,', 'Commissioner of Police', '0878-2262303', 'cp@knr.tspolice.gov.in'),
                (11, 'Khammam', 'Khammam', 'Bhadradri Zone', '08742-224641', 'https://khammam.telangana.gov.in', 11, 'Sri Divakara TS, IAS', 21, '1,401,639', '4,361 km²', 'Major agrarian powerhouse and granite production center in eastern Telangana, crowned by the historic 1,000-year-old Khammam Fort.', '08742-224641', 'collector_kmm@telangana.gov.in', 'Ms. P. Srija, IAS', 'Additional Collector (Local Bodies)', '08742-224174', None, 'Sri Sunil Dutt, IPS RR', 'Commissioner of Police', '08742-220000', 'cp@kmm.tspolice.gov.in'),
                (12, 'Kumuram Bheem Asifabad', 'Asifabad', 'Kaleshwaram Zone', '08733-279401', 'https://asifabad.telangana.gov.in', 12, 'Smt. K. Haritha I.A.S', 15, '515,812', '4,878 km²', 'Named after tribal freedom hero Kumuram Bheem, characterized by Sahyadri hills, rich biodiversity, and tribal culture.', '08733-279401', 'collector-kb@telangana.gov.in', 'Sri Yuvraj Marmat, IAS', 'Additional Collector (Local Bodies)', None, None, 'Ms. Nitika Pant, IPS', 'Superintendent of Police', '08733-279833', None),
                (13, 'Mahabubabad', 'Mahabubabad', 'Bhadradri Zone', '08719-240400', 'https://mahabubabad.telangana.gov.in', 13, 'Ms. Sneha Shabarish, IAS', 16, '774,549', '2,877 km²', 'Rich agrarian district with prominent red chilli and turmeric cultivation, featuring the scenic historic Bayyaram Cheruvu.', '08719-240400', 'collector-mbd@telangana.gov.in', 'Sri Lenin Vatsal Toppo, IAS', 'Additional Collector (Local Bodies)', None, 'additionalcollector12@gmail.com', 'Dr. Shabarish P, IPS', 'Superintendent of Police', '08719-242666, 240000', 'sp@mbd.tspolice.gov.in'),
                (14, 'Mahabubnagar', 'Mahabubnagar', 'Jogulamba Zone', '08542-242210', 'https://mahabubnagar.telangana.gov.in', 14, 'Ms. Khushboo Gupta, IAS', 15, '919,903', '2,738 km²', 'Historically known as Palamoor, home to the ancient 800-year-old Pillalamarri banyan tree and Koilkonda Fort.', '08542-242210', 'collector_mbnr@telangana.gov.in', 'Sri D. Madhusudan Naik, IAS', 'Additional Collector (Local Bodies)', '08542-242459', 'aclbmahabubnagar@gmail.com', 'Smt. Janaki Dharavath, IPS', 'Superintendent of Police', '08542-243300', 'sp@mbnr.tspolice.gov.in'),
                (15, 'Mancherial', 'Mancherial', 'Kaleshwaram Zone', '9492120800', 'https://mancherial.telangana.gov.in', 15, 'Sri Kumar Deepak, IAS', 18, '807,037', '4,016 km²', 'Leading industrial district on the Godavari river, notable for thermal power stations, SCCL coal fields, and cement factories.', '9492120800', 'collector-mncl@telangana.gov.in', 'Sri P. Chandraiah, IAS', 'Additional Collector (Local Bodies)', None, 'ilatripathi@ias.gov.in', 'Sri Aggadi Bhaskar, IPS', 'Deputy Commissioner of Police', '08736-252534', None),
                (16, 'Medak', 'Medak', 'Basara Zone', '08452-223111', 'https://medak.telangana.gov.in', 16, 'Ms. Pratima Singh, IAS', 20, '767,428', '2,786 km²', 'Historic destination famous for the architectural marvel Medak Cathedral, Medak Fort, and Edupayala Vana Durga Bhavani temple.', '08452-223111', 'collector_mdk@telangana.gov.in', 'Sri M. Nagesh', 'Additional Collector (Revenue)', '08452-223222', None, 'Sri D. V. Srinivasa Rao, I.P.S', 'Superintendent of Police', '08452-221666/67', 'sp@mdk.tspolice.gov.in'),
                (17, 'Medchal-Malkajgiri', 'Shamirpet', 'Charminar Zone', '040-29700824', 'https://medchal.telangana.gov.in', 17, 'Sri Mikkilineni Manu Choudary, IAS', 15, '2,440,073', '1,084 km²', 'Dynamic northern gateway to Hyderabad metropolis, hosting premier research institutions (BITS Pilani, Genome Valley) and residential hubs.', '040-29700824', 'collector-mdl@telangana.gov.in', 'Sri Faizan Ahmed, IAS', 'Additional Collector (Local Bodies)', None, 'aclbmedchal@gmail.com', None, None, None, None),
                (18, 'Mulugu', 'Mulugu', 'Kakatiya Zone', '08715-223322', 'https://mulugu.telangana.gov.in', 18, 'Sri Bhorkhade Hemant Sahadeorao, IAS', 9, '257,744', '3,881 km²', 'Eco-tourism and tribal heartland of Telangana, host to Asia\'s largest tribal festival Medaram Sammakka Saralamma Jatara and Laknavaram Lake.', '08715-223322', 'collector-mlg@telangana.gov.in', 'Sri. CH. Mahenderji', 'Additional Collector', '08715-223322', None, 'Sri. Sudhir Ramnath Kekan, IPS', 'Superintendent of Police', None, 'sp-mulugu@tspolice.gov.in'),
                (19, 'Nagarkurnool', 'Nagarkurnool', 'Jogulamba Zone', '08540-230201', 'https://nagarkurnool.telangana.gov.in', 19, 'Sri Hemanta Keshav Patil, IAS', 20, '861,766', '6,545 km²', 'Scenic district flanking Nallamala forests and Krishna river, featuring Srisailam North Bank, Amrabad Tiger Reserve, and waterfalls.', '08540-230201', 'collector-ngkl@telangana.gov.in', 'Smt Aruna Reddy', 'Additional Collector(Revenue)(FAC)', '9100901428', None, 'Dr. PatilSangramsingh Ganapatrao, IPS', 'Superintendent of Police', '08540-230333', 'sp@nkl.tspolice.gov.in'),
                (20, 'Nalgonda', 'Nalgonda', 'Yadadri Zone', '08682-244300', 'https://nalgonda.telangana.gov.in', 20, 'Sri Chandrashekar Badugu, IAS', 31, '1,618,416', '7,122 km²', 'Historical center of the Telangana Armed Struggle, home to the iconic Nagarjuna Sagar Dam, Chaya Someswara Temple, and Devarakonda Fort.', '08682-244300', 'collector_nlgd@telangana.gov.in', 'Y ASHOK REDDY. (FAC)', 'Additional Collector(Local Bodies)', '08682 - 244509', 'jc_nlgd@telangana.gov.in', 'Sri Sharat Chandra Pawar, IPS', 'Superintendent of Police', '08682-222306', 'sp@nlg.tspolice.gov.in'),
                (21, 'Narayanpet', 'Narayanpet', 'Jogulamba Zone', '9000342342', 'https://narayanpet.telangana.gov.in', 21, 'Ms. Chekka Priyanka, IAS', 11, '566,874', '2,336 km²', 'Western border district celebrated across India for traditional Narayanpet GI-tagged handloom cotton and silk sarees.', '9000342342', 'collector-nrpt@telangana.gov.in', 'Sri G. Phaneendra Reddy, IAS', 'Additional Collector (Local Bodies)', None, None, 'Sri. Dr. G. Vineeth IPS', 'Superintendent of Police', None, None),
                (22, 'Nirmal', 'Nirmal', 'Basara Zone', '08734-242300', 'https://nirmal.telangana.gov.in', 22, 'Sri Bhavesh Mishra, IAS', 19, '709,418', '3,845 km²', 'Famous for 400-year-old handcrafted wooden Nirmal Toys and gold lacquered paintings, as well as the Saraswathi Temple at Basar.', '08734-242300', 'collector-nml@telangana.gov.in', 'Sri B. Venkateshwarlu, IAS', 'Additional Collector (Local Bodies)', None, 'jc-nml@telangana.gov.in', 'Dr. G Janaki Sharmila, IPS SPS', 'Superintendent of Police', '08734-240233', None),
                (23, 'Nizamabad', 'Nizamabad', 'Basara Zone', '08462-221966', 'https://nizamabad.telangana.gov.in', 23, 'Smt. Ila Tripati, IAS', 29, '1,571,022', '4,288 km²', 'Major urban center and commercial turmeric market in northern Telangana, featuring Nizamabad Fort and Alisagar park.', '08462-221966', 'collector_nzbd@telangana.gov.in', 'Sri V. Bhujanga Rao', 'Addl. Collector(local bodies)', None, None, 'P. SAI CHAITANYA, IPS.,', 'Commissioner of Police', '08462-232203', 'sp@nzb.ts.gov.in'),
                (24, 'Peddapalli', 'Peddapalli', 'Kaleshwaram Zone', '08728-222099', 'https://peddapalli.telangana.gov.in', 24, 'Sri Koya Sree Harsha, IAS', 14, '795,332', '2,236 km²', 'Industrial center featuring NTPC Ramagundam super thermal power plant, RFCL fertilizer plant, and Dhulikatta Buddhist site.', '08728-222099', 'collector-pdpl@telangana.gov.in', 'Ms. Jalda Arunasri, IAS', 'Additional Collector (Local Bodies)', '7995070714', 'aclbpdpl@gmail.com', 'Sri Ambar Kishor Jha I.P.S', 'Commissioner of Police', None, 'cp.rgm.tspolice@gov.in'),
                (25, 'Rajanna Sircilla', 'Sircilla', 'Kaleshwaram Zone', '08723-238900', 'https://sircilla.telangana.gov.in', 25, 'Ms. Garima Agrawal, IAS', 13, '552,037', '2,019 km²', 'Textile City of Telangana, producing powerloom fabrics, and home to the pilgrimage center Sri Raja Rajeshwara Swamy Temple at Vemulawada.', '08723-238900', 'collector-rsl@telangana.gov.in', 'Sri Gaddam Nagesh', 'Additional Collector Revenue', None, None, 'Sri Gite Mahesh Babasaheb I.P.S', 'Superintendent of Police', None, 'spsircilla@gmail.com'),
                (26, 'Rangareddy', 'Shamshabad', 'Charminar Zone', '040-23235642, 23234774', 'https://rangareddy.telangana.gov.in', 26, 'Sri Narayana Reddy,IAS', 27, '2,446,265', '5,031 km²', 'Economic powerhouse surrounding Hyderabad city, home to Rajiv Gandhi International Airport (RGIA), hardware parks, and pharma SEZs.', '040-23235642, 23234774', 'collector_rr@telangana.gov.in', 'Ms. Kiranmayi Koppisetti, IAS', 'Additional Collector (Local Bodies)', '040-23235830', 'aclb-coll-rr@telangana.gov.in', None, None, None, None),
                (27, 'Sangareddy', 'Sangareddy', 'Basara Zone', '08455-276555', 'https://sangareddy.telangana.gov.in', 27, 'Sri Prateek Jain, IAS', 26, '1,527,628', '4,403 km²', 'Vital industrial and academic belt hosting IIT Hyderabad, major pharma industrial zones, and Singur Dam reservoir.', '08455-276555', 'collector-srd@telangana.gov.in', 'Smt. T.L Sangeetha', 'Additional Collector', None, None, 'Sri. Paritosh Pankaj I.P.S', 'Superintendent of Police', '08455-276600', 'sp@sgr.tspolice.gov.in'),
                (28, 'Siddipet', 'Siddipet', 'Kakatiya Zone', '08457-222100', 'https://siddipet.telangana.gov.in', 28, 'Smt. K. Hymavathi, IAS', 24, '1,012,065', '3,632 km²', 'Model developed district in central Telangana, famous for Gollabhama handloom sarees, Komuravelli Mallanna Temple, and urban ecology projects.', '08457-222100', 'collector-sdpt@telangana.gov.in', 'Smt K. Lakshmi Kiran', 'Additional Collector (Revenue)', None, 'jc-sdpt@telangana.gov.in', 'S. Rashmi Perumal, IPS', 'Commissioner of Police', '08457-226533', 'cp@sdpt.tspolice.gov.in'),
                (29, 'Suryapet', 'Suryapet', 'Yadadri Zone', '9493741740', 'https://suryapet.telangana.gov.in', 29, 'Sri Tejas Nandlal Pawar, IAS', 23, '1,099,529', '3,607 km²', 'Key agricultural hub on the Hyderabad-Vijayawada highway (NH-65), known as Gateway of Telangana, featuring Phanigiri Buddhist site.', '9493741740', 'collector-srpt@telangana.gov.in', 'Sri. B. Hari Singh', 'Additional Collector (Revenue)', None, None, 'Sri K. Narasimha, I.P.S.', 'Superintendent of Police', '08684-254100', 'sp@spt.tspolice.gov.in'),
                (30, 'Vikarabad', 'Vikarabad', 'Charminar Zone', '08416-252001', 'https://vikarabad.telangana.gov.in', 30, 'Sri Deepak Tewari, IAS', 18, '927,140', '3,386 km²', 'Serene district featuring Ananthagiri Hills, birthplace of Musi River, known as a health resort destination with dense forest reserve.', '08416-252001', 'collector-vkb@telangana.gov.in', 'Sri Uma Shanker Prasad, IAS', 'Additional Collector (Local Bodies)', None, None, 'Ms. SnehaMehra, IPS', 'Superintendent of Police', '08416-255601/02', 'sp@vkb.ts.gov.in'),
                (31, 'Wanaparthy', 'Wanaparthy', 'Jogulamba Zone', '08545-233550', 'https://wanaparthy.telangana.gov.in', 31, 'Sri Adarsh Surabhi, IAS', 14, '577,758', '2,152 km²', 'Historic princely seat famous for Wanaparthy Palace, extensive groundnut and paddy cultivation, and major market yards.', '08545-233550', 'collector-wnp@telangana.gov.in', 'Sri N. Kheemya Naik, IAS', 'Additional Collector (Local Bodies)', '08545-233550', None, 'Smt D. Sunitha Reddy, IPS', 'Superintendent of Police', '08545-233321', 'sp@wnp.tspolice.gov.in'),
                (32, 'Warangal', 'Warangal', 'Kakatiya Zone', '0870-2511777', 'https://warangal.telangana.gov.in', 32, 'Smt. M. Satya Sarada Devi, IAS', 13, '718,537', '1,766 km²', 'Monumental citadel of the Kakatiya Dynasty, featuring Warangal Fort with its majestic stone gateways (Keerthi Thoranas) and Bhadrakali Temple.', '0870-2511777', 'collector-wglr@telangana.gov.in', 'Smt. G. Sandhyarani', 'Additional Collector (Revenue)', '0870-2511777', 'collector-wglr@telangana.gov.in', 'N. Swetha, IPS', 'Commissioner of Police', None, 'cp@wrlc.tspolice.gov.in'),
                (33, 'Yadadri Bhuvanagiri', 'Bhuvanagiri', 'Yadadri Zone', '08685-242400', 'https://yadadri.telangana.gov.in', 33, 'Sri Anuraag Jayanti, IAS', 17, '739,448', '3,091 km²', 'Famed pilgrimage center featuring the grand Sri Lakshmi Narasimha Swamy Temple at Yadagirigutta, Bhongir Fort, and Pochampally Ikkat clusters.', '08685-242400', 'collector-ydr@telangana.gov.in', 'A Bhaskar Rao, IAS', 'Additional Collector (Local Bodies)', None, None, 'Sri. Akshansh Yadav, IPS', 'Deputy Commisioner Of Police', '08685-242504', 'dcp-bngr-rck@tspolice.gov.in'),
            ]
            cursor.executemany("""
            INSERT OR REPLACE INTO telangana_districts 
            (district_id, name, headquarters, zone, helpline_number, portal_url, district_no, collector_name, mandals_count, population, area_sq_km, description, collector_phone, collector_email, additional_collector_name, additional_collector_desig, additional_collector_phone, additional_collector_email, police_chief_name, police_chief_desig, police_chief_phone, police_chief_email)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, districts_data)

            # Seed Departments (Idempotent so new departments like TRANSPORT & HMRL are always added)
            dept_data = [
                ('GHMC', 'Greater Hyderabad Municipal Corporation', 'Municipal Administration', 'https://www.ghmc.gov.in', '040-21111111', 'CC Complex, Tank Bund Road, Hyderabad - 500063'),
                ('HMDA', 'Hyderabad Metropolitan Development Authority', 'Urban Development', 'https://www.hmda.gov.in', '040-27003313', 'Swarna Jayanthi Complex, Ameerpet, Hyderabad - 500038'),
                ('TSSPDCL', 'Southern Power Distribution Company of Telangana', 'Energy & Electricity', 'https://www.tssspdcl.com', '1912', 'Mint Compound, Hyderabad - 500063'),
                ('TSNPDCL', 'Northern Power Distribution Company of Telangana', 'Energy & Electricity', 'https://www.tsnpdcl.in', '1800-425-0028', 'Nakkalagutta, Hanamkonda, Warangal - 506001'),
                ('HMWSSB', 'Hyderabad Metropolitan Water Supply & Sewerage Board', 'Water & Sanitation', 'https://www.hyderabadwater.gov.in', '155304', 'Khairatabad, Hyderabad - 500004'),
                ('TGSRTC', 'Telangana State Road Transport Corporation', 'Public Transport', 'https://www.tgsrtc.telangana.gov.in', '040-69440000', 'Bus Bhavan, Musheerabad, Hyderabad - 500020'),
                ('TRANSPORT', 'Telangana Transport Department', 'Transport & Road Safety', 'https://transport.telangana.gov.in', '040-23370081', 'Dr. B.R. Ambedkar Transport Bhavan, Khairatabad, Hyderabad - 500082'),
                ('HMRL', 'Hyderabad Metro Rail Limited', 'Urban Rail & Metro Transit', 'https://hmrl.co.in', '040-23332555', 'Metro Rail Bhavan, Rasoolpura, Begumpet, Hyderabad - 500016'),
                ('MEESEVA', 'MeeSeva Citizen Services Portal', 'Citizen Services', 'https://meeseva.telangana.gov.in', '040-48560012', 'ITE&C Dept, D-Block, BRKR Bhavan, Hyderabad - 500022'),
                ('DHARANI', 'Dharani Integrated Land Records Management', 'Revenue & Registration', 'https://dharani.telangana.gov.in', '1800-599-4788', 'CCLA Office, Nampally, Hyderabad'),
                ('PRAJA_PALANA', 'Praja Palana Public Governance Initiative', 'Welfare & Grievance', 'https://prajapalana.telangana.gov.in', '040-23454071', 'BRKR Bhavan, Hyderabad - 500022')
            ]
            cursor.executemany(
                "INSERT OR IGNORE INTO government_departments (code, name, category, official_portal, toll_free_number, head_office_address) VALUES (?, ?, ?, ?, ?, ?)",
                dept_data
            )

            # Seed Telangana Transport Department RTO District Codes (TG-01 to TG-38)
            rto_data = [
                ('TG-01', 'Adilabad', 'RTA Adilabad', 'Kaleshwaram Zone', '040-23370081', 'https://transport.telangana.gov.in'),
                ('TG-02', 'Karimnagar', 'RTA Karimnagar', 'Kaleshwaram Zone', '040-23370081', 'https://transport.telangana.gov.in'),
                ('TG-03', 'Hanumakonda', 'RTA Hanumakonda (Warangal Urban)', 'Kakatiya Zone', '040-23370081', 'https://transport.telangana.gov.in'),
                ('TG-04', 'Khammam', 'RTA Khammam', 'Bhadradri Zone', '040-23370081', 'https://transport.telangana.gov.in'),
                ('TG-05', 'Nalgonda', 'RTA Nalgonda', 'Yadadri Zone', '040-23370081', 'https://transport.telangana.gov.in'),
                ('TG-06', 'Mahabubnagar', 'RTA Mahabubnagar', 'Jogulamba Zone', '040-23370081', 'https://transport.telangana.gov.in'),
                ('TG-07', 'Rangareddy', 'RTA Rangareddy (Kondapur / Ibrahimpatnam / Uppal)', 'Charminar Zone', '040-23370081', 'https://transport.telangana.gov.in'),
                ('TG-08', 'Medchal-Malkajgiri', 'RTA Medchal-Malkajgiri', 'Charminar Zone', '040-23370081', 'https://transport.telangana.gov.in'),
                ('TG-09', 'Hyderabad', 'RTA Hyderabad Central (Khairatabad)', 'Charminar Zone', '040-23370081', 'https://transport.telangana.gov.in'),
                ('TG-10', 'Hyderabad', 'RTA Hyderabad North (Secunderabad / Trimulgherry)', 'Charminar Zone', '040-23370081', 'https://transport.telangana.gov.in'),
                ('TG-11', 'Hyderabad', 'RTA Hyderabad East (Malakpet)', 'Charminar Zone', '040-23370081', 'https://transport.telangana.gov.in'),
                ('TG-12', 'Hyderabad', 'RTA Hyderabad South (Bandlaguda)', 'Charminar Zone', '040-23370081', 'https://transport.telangana.gov.in'),
                ('TG-13', 'Hyderabad', 'RTA Hyderabad West (Tolichowki)', 'Charminar Zone', '040-23370081', 'https://transport.telangana.gov.in'),
                ('TG-14', 'Hyderabad', 'RTA Hyderabad (Reserved Series)', 'Charminar Zone', '040-23370081', 'https://transport.telangana.gov.in'),
                ('TG-15', 'Sangareddy', 'RTA Sangareddy', 'Basara Zone', '040-23370081', 'https://transport.telangana.gov.in'),
                ('TG-16', 'Nizamabad', 'RTA Nizamabad', 'Basara Zone', '040-23370081', 'https://transport.telangana.gov.in'),
                ('TG-17', 'Kamareddy', 'RTA Kamareddy', 'Basara Zone', '040-23370081', 'https://transport.telangana.gov.in'),
                ('TG-18', 'Nirmal', 'RTA Nirmal', 'Basara Zone', '040-23370081', 'https://transport.telangana.gov.in'),
                ('TG-19', 'Mancherial', 'RTA Mancherial', 'Kaleshwaram Zone', '040-23370081', 'https://transport.telangana.gov.in'),
                ('TG-20', 'Kumuram Bheem Asifabad', 'RTA Kumuram Bheem Asifabad', 'Kaleshwaram Zone', '040-23370081', 'https://transport.telangana.gov.in'),
                ('TG-21', 'Jagtial', 'RTA Jagtial', 'Kaleshwaram Zone', '040-23370081', 'https://transport.telangana.gov.in'),
                ('TG-22', 'Peddapalli', 'RTA Peddapalli', 'Kaleshwaram Zone', '040-23370081', 'https://transport.telangana.gov.in'),
                ('TG-23', 'Rajanna Sircilla', 'RTA Rajanna Sircilla', 'Kaleshwaram Zone', '040-23370081', 'https://transport.telangana.gov.in'),
                ('TG-24', 'Warangal', 'RTA Warangal (Rural)', 'Kakatiya Zone', '040-23370081', 'https://transport.telangana.gov.in'),
                ('TG-25', 'Jayashankar Bhupalpally', 'RTA Jayashankar Bhupalpally', 'Basara Zone', '040-23370081', 'https://transport.telangana.gov.in'),
                ('TG-26', 'Mahabubabad', 'RTA Mahabubabad', 'Bhadradri Zone', '040-23370081', 'https://transport.telangana.gov.in'),
                ('TG-27', 'Jangaon', 'RTA Jangaon', 'Kakatiya Zone', '040-23370081', 'https://transport.telangana.gov.in'),
                ('TG-28', 'Bhadradri Kothagudem', 'RTA Bhadradri Kothagudem', 'Basara Zone', '040-23370081', 'https://transport.telangana.gov.in'),
                ('TG-29', 'Suryapet', 'RTA Suryapet', 'Yadadri Zone', '040-23370081', 'https://transport.telangana.gov.in'),
                ('TG-30', 'Yadadri Bhuvanagiri', 'RTA Yadadri Bhuvanagiri', 'Yadadri Zone', '040-23370081', 'https://transport.telangana.gov.in'),
                ('TG-31', 'Nagarkurnool', 'RTA Nagarkurnool', 'Jogulamba Zone', '040-23370081', 'https://transport.telangana.gov.in'),
                ('TG-32', 'Wanaparthy', 'RTA Wanaparthy', 'Jogulamba Zone', '040-23370081', 'https://transport.telangana.gov.in'),
                ('TG-33', 'Jogulamba Gadwal', 'RTA Jogulamba Gadwal', 'Jogulamba Zone', '040-23370081', 'https://transport.telangana.gov.in'),
                ('TG-34', 'Vikarabad', 'RTA Vikarabad', 'Charminar Zone', '040-23370081', 'https://transport.telangana.gov.in'),
                ('TG-35', 'Medak', 'RTA Medak', 'Basara Zone', '040-23370081', 'https://transport.telangana.gov.in'),
                ('TG-36', 'Siddipet', 'RTA Siddipet', 'Kakatiya Zone', '040-23370081', 'https://transport.telangana.gov.in'),
                ('TG-37', 'Mulugu', 'RTA Mulugu', 'Kakatiya Zone', '040-23370081', 'https://transport.telangana.gov.in'),
                ('TG-38', 'Narayanpet', 'RTA Narayanpet', 'Jogulamba Zone', '040-23370081', 'https://transport.telangana.gov.in'),
            ]
            cursor.executemany("""
            INSERT OR REPLACE INTO transport_rto_offices (rto_code, district_name, office_name, zone, helpline, portal_url)
            VALUES (?, ?, ?, ?, ?, ?)
            """, rto_data)

            # Seed Default Profiles for Verification & Demo
            cursor.execute("SELECT COUNT(*) FROM profiles")
            if settings.demo_enabled and cursor.fetchone()[0] == 0:
                now_str = datetime.now(timezone.utc).isoformat()
                sample_users = [
                    # Admin
                    (str(uuid.uuid4()), DEMO_ACCOUNTS["admin"]["email"], hash_password(DEMO_ACCOUNTS["admin"]["password"]), "Suresh Kumar IAS", "+91-9440001001", "ADMIN", "Information Technology, Electronics & Communications", "Hyderabad", "TG-IAS-081", "Principal Secretary & System Administrator", "active", 1, now_str, now_str),
                    # Verified Official (GHMC, TSSPDCL Electricity, Transport)
                    (str(uuid.uuid4()), DEMO_ACCOUNTS["official_verified"]["email"], hash_password(DEMO_ACCOUNTS["official_verified"]["password"]), "K. Madhavi Rao", "+91-9440002002", "OFFICIAL", "Greater Hyderabad Municipal Corporation", "Hyderabad", "GHMC-EN-4412", "Executive Engineer (Town Planning)", "active", 1, now_str, now_str),
                    (str(uuid.uuid4()), DEMO_ACCOUNTS["official_electricity"]["email"], hash_password(DEMO_ACCOUNTS["official_electricity"]["password"]), "V. Srinivasulu", "+91-9440002019", "OFFICIAL", "Southern Power Distribution Company of Telangana", "Hyderabad", "TSSPDCL-ADE-1912", "Assistant Divisional Engineer (Operations)", "active", 1, now_str, now_str),
                    (str(uuid.uuid4()), DEMO_ACCOUNTS["official_transport"]["email"], hash_password(DEMO_ACCOUNTS["official_transport"]["password"]), "Demo Transport Official", None, "OFFICIAL", "Telangana Transport Department", "Hyderabad", None, "Regional Transport Officer", "active", 1, now_str, now_str),
                    # Pending Official (Demonstrating mandatory admin approval workflow!)
                    (str(uuid.uuid4()), DEMO_ACCOUNTS["official_pending"]["email"], hash_password(DEMO_ACCOUNTS["official_pending"]["password"]), "R. Naresh Reddy", "+91-9440003003", "OFFICIAL", "Southern Power Distribution Company of Telangana", "Rangareddy", "TSSPDCL-AE-992", "Assistant Engineer (Operations)", "pending_verification", 1, now_str, now_str),
                    # Citizen
                    (str(uuid.uuid4()), DEMO_ACCOUNTS["citizen"]["email"], hash_password(DEMO_ACCOUNTS["citizen"]["password"]), "Kavitha Reddy", "+91-9848012345", "CITIZEN", None, "Hyderabad", None, None, "active", 1, now_str, now_str)
                ]
                cursor.executemany("""
                INSERT INTO profiles (id, email, hashed_password, full_name, phone, role, department, district, gov_employee_id, designation, status, is_otp_verified, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, sample_users)

            conn.commit()

    # --- SUPABASE STORAGE / LOCAL STORAGE ---

    def store_file(self, filename: str, content: bytes) -> str:
        """
        Store original document file securely in Storage (Supabase Storage or local secure folder).
        Never stores large binary payloads directly in SQL rows.
        """
        safe_name = f"{uuid.uuid4()}_{filename.replace(' ', '_')}"
        file_path = STORAGE_DOCS_DIR / safe_name
        with open(file_path, "wb") as f:
            f.write(content)
        
        # If live Supabase is configured, push to bucket 'hybo-documents'
        if self.use_supabase:
            try:
                headers = {
                    "apikey": settings.SUPABASE_SERVICE_ROLE_KEY,
                    "Authorization": f"Bearer {settings.SUPABASE_SERVICE_ROLE_KEY}",
                }
                upload_url = f"{settings.SUPABASE_URL}/storage/v1/object/{settings.SUPABASE_STORAGE_BUCKET}/{safe_name}"
                with httpx.Client(timeout=15.0) as client:
                    resp = client.post(upload_url, headers=headers, content=content)
                    if resp.status_code in (200, 201):
                        return f"supabase://{settings.SUPABASE_STORAGE_BUCKET}/{safe_name}"
            except Exception as e:
                # Graceful fallback to local storage
                pass

        return str(file_path)

    # --- PROFILES & AUTH ---

    def create_profile(self, profile_data: Dict[str, Any]) -> Dict[str, Any]:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
            INSERT INTO profiles (id, email, hashed_password, full_name, phone, role, department, district, gov_employee_id, designation, status, is_otp_verified, created_at, updated_at)
            VALUES (:id, :email, :hashed_password, :full_name, :phone, :role, :department, :district, :gov_employee_id, :designation, :status, :is_otp_verified, :created_at, :updated_at)
            """, profile_data)
            conn.commit()
            return profile_data

    def get_profile_by_email(self, email: str) -> Optional[Dict[str, Any]]:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM profiles WHERE lower(email) = lower(?)", (email,))
            row = cursor.fetchone()
            if row:
                return dict(row)
            return None

    def get_profile_by_id(self, user_id: str) -> Optional[Dict[str, Any]]:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM profiles WHERE id = ?", (user_id,))
            row = cursor.fetchone()
            if row:
                return dict(row)
            return None

    def update_profile_status(self, user_id: str, status: str) -> bool:
        now_str = datetime.now(timezone.utc).isoformat()
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("UPDATE profiles SET status = ?, updated_at = ? WHERE id = ?", (status, now_str, user_id))
            conn.commit()
            return cursor.rowcount > 0

    def list_pending_officials(self) -> List[Dict[str, Any]]:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
            SELECT id, email, full_name, phone, role, department, district, gov_employee_id, designation, status, is_otp_verified, created_at
            FROM profiles 
            WHERE role = 'OFFICIAL' AND status = 'pending_verification'
            ORDER BY created_at DESC
            """)
            return [dict(r) for r in cursor.fetchall()]

    # --- OTP MANAGEMENT ---

    def save_otp(self, email: str, otp_hash: str, expires_at: str, purpose: str = "registration") -> str:
        otp_id = str(uuid.uuid4())
        now_str = datetime.now(timezone.utc).isoformat()
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
            INSERT INTO otp_verifications (id, email, otp_hash, purpose, attempts, expires_at, created_at)
            VALUES (?, ?, ?, ?, 0, ?, ?)
            """, (otp_id, email.lower(), otp_hash, purpose, expires_at, now_str))
            conn.commit()
            return otp_id

    def verify_otp_entry(self, email: str, otp_code: str, purpose: str = "registration") -> bool:
        from app.auth import verify_otp_hash

        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
            SELECT id, otp_hash, attempts, expires_at 
            FROM otp_verifications 
            WHERE lower(email) = lower(?) AND purpose = ?
            ORDER BY created_at DESC LIMIT 1
            """, (email, purpose))
            row = cursor.fetchone()
            if not row:
                return False

            otp_id, stored_hash, attempts, expires_at_str = row
            if attempts >= 5:
                return False

            # Check expiration
            expires_at = datetime.fromisoformat(expires_at_str)
            if datetime.now(timezone.utc) > expires_at:
                return False

            if verify_otp_hash(otp_code, stored_hash):
                # Mark profile as OTP verified
                cursor.execute("UPDATE profiles SET is_otp_verified = 1 WHERE lower(email) = lower(?)", (email,))
                cursor.execute("DELETE FROM otp_verifications WHERE id = ?", (otp_id,))
                conn.commit()
                return True
            else:
                cursor.execute("UPDATE otp_verifications SET attempts = attempts + 1 WHERE id = ?", (otp_id,))
                conn.commit()
                return False

    # --- DOCUMENTS & CHUNKS ---

    def create_document(self, doc_data: Dict[str, Any]):
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
            INSERT INTO documents (
                document_id, filename, file_type, department, district, category, source, source_url,
                access_level, required_role, storage_path, file_size_bytes, version, processing_status,
                error_message, uploaded_by, uploaded_at, updated_at
            ) VALUES (
                :document_id, :filename, :file_type, :department, :district, :category, :source, :source_url,
                :access_level, :required_role, :storage_path, :file_size_bytes, :version, :processing_status,
                :error_message, :uploaded_by, :uploaded_at, :updated_at
            )
            """, doc_data)
            conn.commit()

    def update_document_status(self, document_id: str, status: str, error_msg: Optional[str] = None):
        now_str = datetime.now(timezone.utc).isoformat()
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
            UPDATE documents 
            SET processing_status = ?, error_message = ?, updated_at = ?
            WHERE document_id = ?
            """, (status, error_msg, now_str, document_id))
            conn.commit()

    def insert_chunks(self, chunks: List[Dict[str, Any]]):
        with self.get_connection() as conn:
            cursor = conn.cursor()
            records = [
                (
                    c["chunk_id"],
                    c["document_id"],
                    c["chunk_index"],
                    c["chunk_content"],
                    c.get("token_count", 0),
                    json.dumps(c.get("embedding", [])),
                    json.dumps(c.get("metadata", {})),
                    datetime.now(timezone.utc).isoformat()
                )
                for c in chunks
            ]
            cursor.executemany("""
            INSERT INTO document_chunks (
                chunk_id, document_id, chunk_index, chunk_content, token_count, embedding_json, metadata_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, records)
            conn.commit()

    def list_documents(self, user_role: str = "CITIZEN", user_dept: Optional[str] = None) -> List[Dict[str, Any]]:
        """List documents filtered strictly by permissions."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            if user_role == "ADMIN":
                query = "SELECT * FROM documents ORDER BY uploaded_at DESC"
                cursor.execute(query)
            elif user_role == "OFFICIAL":
                if not user_dept:
                    query = "SELECT * FROM documents WHERE access_level = 'PUBLIC' ORDER BY uploaded_at DESC"
                    cursor.execute(query)
                else:
                    query = """
                    SELECT * FROM documents 
                    WHERE access_level = 'PUBLIC' 
                       OR (access_level = 'OFFICIAL_INTERNAL' AND (department = ? OR department = 'All Departments'))
                    ORDER BY uploaded_at DESC
                    """
                    cursor.execute(query, (user_dept,))
            else:
                # CITIZEN can ONLY see PUBLIC
                query = "SELECT * FROM documents WHERE access_level = 'PUBLIC' ORDER BY uploaded_at DESC"
                cursor.execute(query)
            
            return [dict(r) for r in cursor.fetchall()]

    def delete_document(self, document_id: str) -> bool:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM document_chunks WHERE document_id = ?", (document_id,))
            cursor.execute("DELETE FROM documents WHERE document_id = ?", (document_id,))
            conn.commit()
            return cursor.rowcount > 0

    # --- PERMISSION-AWARE RETRIEVAL (PGVECTOR / LOCAL VECTOR ENGINE) ---

    def search_similar_chunks(
        self,
        query_vector: List[float],
        user_role: str,
        user_department: Optional[str] = None,
        top_k: int = 5,
        threshold: float = 0.25
    ) -> List[Dict[str, Any]]:
        """
        PERMISSION-AWARE RETRIEVAL:
        1. Role and Access-Level checks MUST occur before returning chunks.
        2. Never retrieve confidential chunks and then ask LLM to hide them.
        3. Citizens only retrieve PUBLIC.
        4. Verified Officials retrieve PUBLIC + OFFICIAL_INTERNAL for their department.
        5. Admin retrieves all.
        """
        # If Supabase RPC is available, call match_document_chunks
        if self.use_supabase:
            try:
                rpc_url = f"{settings.SUPABASE_URL}/rest/v1/rpc/match_document_chunks"
                headers = {
                    "apikey": settings.SUPABASE_SERVICE_ROLE_KEY,
                    "Authorization": f"Bearer {settings.SUPABASE_SERVICE_ROLE_KEY}",
                    "Content-Type": "application/json"
                }
                body = {
                    "query_embedding": query_vector,
                    "match_threshold": threshold,
                    "match_count": top_k,
                    "user_role_param": user_role,
                    "user_department_param": user_department
                }
                with httpx.Client(timeout=10.0) as client:
                    resp = client.post(rpc_url, headers=headers, json=body)
                    if resp.status_code == 200:
                        return resp.json()
            except Exception:
                pass  # Seamless fallback to local vector matching

        # Local Vector Cosine Similarity Search
        import math

        def cosine_similarity(v1: List[float], v2: List[float]) -> float:
            if not v1 or not v2 or len(v1) != len(v2):
                return 0.0
            dot = sum(a * b for a, b in zip(v1, v2))
            norm1 = math.sqrt(sum(a * a for a in v1))
            norm2 = math.sqrt(sum(b * b for b in v2))
            if norm1 == 0.0 or norm2 == 0.0:
                return 0.0
            return dot / (norm1 * norm2)

        with self.get_connection() as conn:
            cursor = conn.cursor()
            
            # CRITICAL: Permission filtering directly in the SQL join before similarity evaluation
            if user_role == "ADMIN":
                query = """
                SELECT dc.chunk_id, dc.document_id, dc.chunk_content, dc.embedding_json, dc.metadata_json,
                       d.filename, d.department, d.district, d.category, d.source, d.source_url, d.access_level, d.required_role, d.version
                FROM document_chunks dc
                JOIN documents d ON dc.document_id = d.document_id
                WHERE d.processing_status = 'indexed'
                """
                cursor.execute(query)
            elif user_role == "OFFICIAL":
                if not user_department:
                    query = """
                    SELECT dc.chunk_id, dc.document_id, dc.chunk_content, dc.embedding_json, dc.metadata_json,
                           d.filename, d.department, d.district, d.category, d.source, d.source_url, d.access_level, d.required_role, d.version
                    FROM document_chunks dc
                    JOIN documents d ON dc.document_id = d.document_id
                    WHERE d.processing_status = 'indexed'
                      AND d.access_level = 'PUBLIC'
                    """
                    cursor.execute(query)
                else:
                    query = """
                    SELECT dc.chunk_id, dc.document_id, dc.chunk_content, dc.embedding_json, dc.metadata_json,
                           d.filename, d.department, d.district, d.category, d.source, d.source_url, d.access_level, d.required_role, d.version
                    FROM document_chunks dc
                    JOIN documents d ON dc.document_id = d.document_id
                    WHERE d.processing_status = 'indexed'
                      AND (
                          d.access_level = 'PUBLIC' 
                          OR (d.access_level = 'OFFICIAL_INTERNAL' AND (d.department = ? OR d.department = 'All Departments'))
                      )
                    """
                    cursor.execute(query, (user_department,))
            else:
                # CITIZEN can ONLY see PUBLIC documents
                query = """
                SELECT dc.chunk_id, dc.document_id, dc.chunk_content, dc.embedding_json, dc.metadata_json,
                       d.filename, d.department, d.district, d.category, d.source, d.source_url, d.access_level, d.required_role, d.version
                FROM document_chunks dc
                JOIN documents d ON dc.document_id = d.document_id
                WHERE d.processing_status = 'indexed'
                  AND d.access_level = 'PUBLIC'
                """
                cursor.execute(query)

            rows = cursor.fetchall()

        matched = []
        for r in rows:
            emb_str = r["embedding_json"]
            if not emb_str:
                continue
            emb = json.loads(emb_str)
            sim = cosine_similarity(query_vector, emb)
            if sim >= threshold:
                meta = json.loads(r["metadata_json"]) if r["metadata_json"] else {}
                meta.update({
                    "filename": r["filename"],
                    "department": r["department"],
                    "district": r["district"],
                    "category": r["category"],
                    "source": r["source"],
                    "source_url": r["source_url"],
                    "access_level": r["access_level"],
                    "required_role": r["required_role"],
                    "version": r["version"]
                })
                matched.append({
                    "chunk_id": r["chunk_id"],
                    "document_id": r["document_id"],
                    "chunk_content": r["chunk_content"],
                    "similarity": sim,
                    "metadata": meta
                })

        matched.sort(key=lambda x: x["similarity"], reverse=True)
        return matched[:top_k]

    # --- AUDIT LOGS ---

    def log_audit(self, entry: Dict[str, Any]):
        if not settings.ENABLE_AUDIT_LOGGING:
            return
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
            INSERT INTO audit_logs (log_id, user_id, user_role, action, resource_type, resource_id, ip_address, status, details_json, created_at)
            VALUES (:log_id, :user_id, :user_role, :action, :resource_type, :resource_id, :ip_address, :status, :details_json, :created_at)
            """, entry)
            conn.commit()

    def get_audit_logs(self, limit: int = 50) -> List[Dict[str, Any]]:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM audit_logs ORDER BY created_at DESC LIMIT ?", (limit,))
            rows = cursor.fetchall()
            logs = []
            for r in rows:
                item = dict(r)
                if item["details_json"]:
                    try:
                        item["details"] = json.loads(item["details_json"])
                    except Exception:
                        item["details"] = {"raw": item["details_json"]}
                else:
                    item["details"] = {}
                logs.append(item)
            return logs

    # --- DISTRICTS & DEPARTMENTS ---

    def list_districts(self) -> List[Dict[str, Any]]:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM telangana_districts ORDER BY name ASC")
            return [dict(r) for r in cursor.fetchall()]

    def get_district_by_name_or_id(self, ident: str) -> Optional[Dict[str, Any]]:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            # Try numeric district_id or district_no first
            if ident.isdigit():
                cursor.execute("SELECT * FROM telangana_districts WHERE district_id = ? OR district_no = ?", (int(ident), int(ident)))
                row = cursor.fetchone()
                if row:
                    return dict(row)
            # Try name match (case-insensitive) or slug match
            cursor.execute("SELECT * FROM telangana_districts WHERE LOWER(name) = LOWER(?)", (ident.strip(),))
            row = cursor.fetchone()
            if row:
                return dict(row)
            # Try partial/normalized match (e.g. "bhadradri-kothagudem" or "medchal-malkajgiri")
            clean_ident = ident.lower().replace("-", " ").replace("_", " ").strip()
            cursor.execute("SELECT * FROM telangana_districts WHERE LOWER(REPLACE(name, '-', ' ')) = ? OR LOWER(name) LIKE ?", 
                           (clean_ident, f"%{clean_ident}%"))
            row = cursor.fetchone()
            return dict(row) if row else None

    def list_departments(self) -> List[Dict[str, Any]]:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM government_departments ORDER BY name ASC")
            return [dict(r) for r in cursor.fetchall()]

    def list_rto_offices(self, district: Optional[str] = None) -> List[Dict[str, Any]]:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            if district:
                clean = district.strip().lower().replace("-", " ")
                cursor.execute(
                    "SELECT * FROM transport_rto_offices WHERE LOWER(REPLACE(district_name, '-', ' ')) LIKE ? OR LOWER(rto_code) LIKE ? ORDER BY rto_code ASC",
                    (f"%{clean}%", f"%{clean}%")
                )
            else:
                cursor.execute("SELECT * FROM transport_rto_offices ORDER BY rto_code ASC")
            return [dict(r) for r in cursor.fetchall()]

    # --- CHAT & TRANSLATION CACHE ---

    def get_translation(self, message_id: str, language: str) -> Optional[str]:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT translated_content FROM message_translations WHERE message_id = ? AND language = ?", 
                           (message_id, language))
            row = cursor.fetchone()
            return row["translated_content"] if row else None

    def save_translation(self, message_id: str, language: str, translated_content: str):
        now_str = datetime.now(timezone.utc).isoformat()
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
            INSERT OR REPLACE INTO message_translations (id, message_id, language, translated_content, created_at)
            VALUES (?, ?, ?, ?, ?)
            """, (str(uuid.uuid4()), message_id, language, translated_content, now_str))
            conn.commit()

    def ensure_chat_session(self, session_id: str, user_id: Optional[str] = None,
                            title: str = "HYBO Assistance") -> str:
        now_str = datetime.now(timezone.utc).isoformat()
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                INSERT OR IGNORE INTO chat_sessions
                (session_id, user_id, title, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (session_id, user_id, title, now_str, now_str),
            )
            cursor.execute(
                "UPDATE chat_sessions SET updated_at = ? WHERE session_id = ?",
                (now_str, session_id),
            )
            conn.commit()
        return session_id

    def save_chat_message(self, message: Dict[str, Any]):
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
            INSERT OR REPLACE INTO chat_messages 
            (message_id, session_id, sender, content, language, original_language, sources_json, is_telangana_scope, response_type, created_at)
            VALUES (:message_id, :session_id, :sender, :content, :language, :original_language, :sources_json, :is_telangana_scope, :response_type, :created_at)
            """, message)
            conn.commit()


db = DatabaseAdapter()
