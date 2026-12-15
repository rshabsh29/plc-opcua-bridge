// Global variable list for the demo. Add it to your CODESYS application as
// a GVL named "GVL_Bridge" and tick it in the Symbol Configuration.
{attribute 'qualified_only'}
VAR_GLOBAL
    rTankLevel      : REAL := 50.0;     // %
    rTankTemp       : REAL := 22.0;     // degC
    rFlowIn         : REAL;             // l/min
    bPumpRunning    : BOOL := TRUE;
    bHighLevelAlarm : BOOL;
    udiCycleCount   : UDINT;
    sState          : STRING(20) := 'INIT';
    stMotor         : ST_Motor;
END_VAR
