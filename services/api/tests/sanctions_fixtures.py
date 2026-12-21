"""[MOCK] Synthetic sanctions list files in the official formats (UN XML, UK CSV).

Every name here is invented for tests. The layout follows the real files: the UN
CONSOLIDATED_LIST (INDIVIDUALS / ENTITIES, aliases, zoned dates) and the FCDO UK Sanctions List
CSV (a "Report Date" line, one row per name and address, ships included).
"""

from __future__ import annotations

UN_XML = b"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<CONSOLIDATED_LIST dateGenerated="2026-12-18T00:00:03.414Z">
  <INDIVIDUALS>
    <INDIVIDUAL>
      <DATAID>900001</DATAID>
      <FIRST_NAME>ZORAN</FIRST_NAME>
      <SECOND_NAME>KAPLANOVIC</SECOND_NAME>
      <THIRD_NAME>VESTRA</THIRD_NAME>
      <UN_LIST_TYPE>TEST</UN_LIST_TYPE>
      <REFERENCE_NUMBER>TSi.001</REFERENCE_NUMBER>
      <LISTED_ON>2015-07-01-04:00</LISTED_ON>
      <NATIONALITY><VALUE>Testland</VALUE></NATIONALITY>
      <INDIVIDUAL_ALIAS>
        <QUALITY>Good</QUALITY><ALIAS_NAME>Zoran Kaplan</ALIAS_NAME>
      </INDIVIDUAL_ALIAS>
      <INDIVIDUAL_ALIAS><QUALITY /><ALIAS_NAME /></INDIVIDUAL_ALIAS>
      <INDIVIDUAL_DATE_OF_BIRTH><TYPE_OF_DATE>EXACT</TYPE_OF_DATE><YEAR>1970</YEAR></INDIVIDUAL_DATE_OF_BIRTH>
    </INDIVIDUAL>
  </INDIVIDUALS>
  <ENTITIES>
    <ENTITY>
      <DATAID>900101</DATAID>
      <FIRST_NAME>NORTHWIND QUARRY TRADING COMPANY</FIRST_NAME>
      <UN_LIST_TYPE>TEST</UN_LIST_TYPE>
      <REFERENCE_NUMBER>TSe.001</REFERENCE_NUMBER>
      <LISTED_ON>2018-03-05</LISTED_ON>
      <ENTITY_ALIAS>
        <QUALITY>a.k.a.</QUALITY><ALIAS_NAME>Northwind Quarry</ALIAS_NAME>
      </ENTITY_ALIAS>
    </ENTITY>
  </ENTITIES>
</CONSOLIDATED_LIST>
"""

_UK_HEADER = (
    "Last Updated,Unique ID,OFSI Group ID,UN Reference Number,Name 6,Name 1,Name 2,Name 3,"
    "Name 4,Name 5,Name type,Alias strength,Title,Regime Name,Designation Type,"
    "Date Designated,D.O.B,Nationality(/ies)"
)
UK_CSV = (
    "\ufeffReport Date: 16-Dec-2026\n"
    + _UK_HEADER
    + "\n"
    + "01/12/2026,TST0001,1,,QUILLBRANDT,Odessa,Marit,,,,Primary Name,,,"
    "Test Regime,Individual,02/03/2020,12/05/1975,Testland\n"
    + "01/12/2026,TST0001,1,,QUILLBRANDT,Odessa,Marit,,,,Primary Name,,,"
    "Test Regime,Individual,02/03/2020,12/05/1975,Testland\n"
    + "01/12/2026,TST0001,1,,QUILLBRANDT,Dessa,,,,,Alias,Good quality a.k.a,,"
    "Test Regime,Individual,02/03/2020,,\n"
    + "01/12/2026,TST0002,2,,BLACKFEN HOLDINGS LIMITED,,,,,,Primary Name,,,"
    "Test Regime,Entity,04/04/2021,,\n" + "01/12/2026,TST0003,3,,MV TESTSHIP,,,,,,Primary Name,,,"
    "Test Regime,Ship,04/04/2021,,\n"
).encode()

BILLION_LAUGHS = b"""<?xml version="1.0"?>
<!DOCTYPE lolz [<!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;">]>
<CONSOLIDATED_LIST dateGenerated="2026-12-18T00:00:00Z">&lol2;</CONSOLIDATED_LIST>
"""
