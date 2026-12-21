from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

NORM_PATH = Path(__file__).resolve().parents[1] / "sql" / "mysql" / "normalize.py"
SPEC = importlib.util.spec_from_file_location("normalize", NORM_PATH)
assert SPEC and SPEC.loader
normalize_mod = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(normalize_mod)


SAMPLE_DUMP = """-- MySQL dump 10.13
/*!40101 SET @OLD_CHARACTER_SET_CLIENT=@@CHARACTER_SET_CLIENT */;
/*!50503 SET NAMES utf8mb4 */;

DROP TABLE IF EXISTS `ems_readings`;
/*!40101 SET @saved_cs_client     = @@character_set_client */;
/*!50503 SET character_set_client = utf8mb4 */;
CREATE TABLE `ems_readings` (
  `id` int NOT NULL AUTO_INCREMENT,
  PRIMARY KEY (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=12345 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;   
/*!40101 SET character_set_client = @saved_cs_client */;
DELIMITER ;;
/*!50003 CREATE*/ /*!50017 DEFINER=`smartcampus`@`localhost`*/ /*!50003 TRIGGER `ems_readings_ai` AFTER INSERT ON `ems_readings` FOR EACH ROW INSERT INTO ems_latest VALUES (NEW.id) */;;
DELIMITER ;


/*!50003 SET sql_mode              = @saved_sql_mode */ ;
"""


class NormalizeSchemaTests(unittest.TestCase):
    def test_rules_and_trigger_preserved(self) -> None:
        got = normalize_mod.normalize_sql(SAMPLE_DUMP)
        self.assertNotIn("-- MySQL dump", got)
        self.assertNotIn("SET NAMES", got)
        self.assertNotIn("SET @saved_cs_client", got)
        self.assertNotIn("SET sql_mode", got)
        self.assertNotIn("DEFINER=", got)
        self.assertNotIn("AUTO_INCREMENT=12345", got)
        self.assertIn(
            "CREATE TRIGGER `ems_readings_ai` AFTER INSERT ON `ems_readings` "
            "FOR EACH ROW INSERT INTO ems_latest VALUES (NEW.id)",
            got,
        )
        self.assertNotIn("\n\n\n", got)
        for line in got.splitlines():
            self.assertEqual(line, line.rstrip())
        self.assertTrue(got.endswith("\n"))
        self.assertFalse(got.startswith("\n"))


if __name__ == "__main__":
    unittest.main()
